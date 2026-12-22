# Project Lena
# Copyright (C) 2026 James (UmbraNocti)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
# Contact: [ProjectLenaAI@gmail.com]

"""
controller.py: Lena's entry point. Run it with  python3 controller.py

It is the Flask app, its routes and start-up, and nothing else. Everything a route needs lives in its own module:

    lena_config.py     paths, settings.txt, prompt loading, fixed text
    lena_state.py      the live state of the running Lena, in one place (read as lena_state.x, never imported by name)
    memory_gateway.py  recall.py / seed.py and their start-up check
    conversation.py    the conversational pipeline, short-term memory, the image gate, bulk ingestion, LOG.txt
    dream_control.py   the dream cycle and the idle timer
    bridge_host.py     bridges: the external contract and the internal one (BridgeServices)
    director_session.py  Director Mode (Ghost Writer)

Every way in (the chat box, an external bridge, the game bridge) ends in conversation.run_conversational_pipeline().
"""

import logging
import os
import re
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory

import consolelog
import director_helpers
import lena_state
import llm_client
from bridge_host import start_bridge, stop_bridge
from conversation import handle_bulk_ingestion, run_conversational_pipeline, start_image_job
from director_session import dossier_rebuild_status, director_turn, reset_director_state, start_dossier_rebuild
from dream_control import request_stop_dream_and_wait, reset_idle_timer, run_dream, run_dream_sync
from lena_config import (
    BRIDGES, IMAGES_DIR, ROOT, SETTINGS, config_report, coprocessing_enabled, load_settings, logs_enabled,
    long_form_threshold, open_on_host, open_settings_file, reload_settings_command,
)
from memory_gateway import (
    canon_report, check_memory_scripts, ensure_wal_mode, move_canon, move_records, rename_canon, revert_move,
)

app = Flask(__name__)


class _SuppressDreamStatusLog(logging.Filter):
    """Keeps the /dream/status poll off the console without touching any
    other request logging — it fires every 20s from the UI and adds nothing
    worth seeing at the terminal."""
    def filter(self, record):
        return "/dream/status" not in record.getMessage()


logging.getLogger("werkzeug").addFilter(_SuppressDreamStatusLog())


def restart_process():
    """Stops background work, then re-executes this process in place."""
    print("[RESTART] Restarting Lena...")
    try:
        request_stop_dream_and_wait()
        if lena_state.bridge_active:
            stop_bridge()
    except Exception as e:
        print(f"[RESTART][WARNING] Clean stop failed, restarting anyway: {e}")
    os.environ["LENA_RESTARTED"] = "1"   # tells main() not to open a second browser tab
    sys.stdout.flush()
    sys.stderr.flush()
    # The web server's listening socket is inheritable, so it would survive the exec and the new process could not
    # bind its own port ("Address already in use") and would exit. Close every descriptor above stdin/stdout/stderr.
    os.closerange(3, 65536)
    os.execv(sys.executable, [sys.executable] + sys.argv)


def current_light_state():
    """Persistent indicator-light state, independent of any single request."""
    if lena_state.dream_running:
        return "dream"
    if lena_state.bridge_active:
        return "bridge"
    return "idle"


# The web UI is one static page, ui.html, read once at start-up (an edit to it needs !restart).
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════════════
# Escape commands
# ══════════════════════════════════════════════════════════════════════════════

# Every escape command, as !help lists it. A new command gets a row here.
COMMANDS = [
    ("!help", "this list"),
    ("!canon", "every canon in memory, with what is in it"),
    ("!move <canon> > <canon>", "moves everything remembered in one canon into another (merged if it exists; "
                                "story files stay where they are)"),
    ("!unmove [n]", "lists the moves that can be undone (kept 60 days, game retcons included); !unmove 2 undoes the second"),
    ("!rename <canon> > <name>", "renames a canon and its story file together (never merges: a taken name gets a number)"),
    ("!stories", "opens the stories folder in the file browser"),
    ("!dream", "runs a dream cycle now"),
    ("!settings", "opens settings.txt"),
    ("!reload", "re-reads the settings and reports problems"),
    ("!restart", "restarts Lena in place (a new port or bridge script)"),
    ("!<bridge>", "starts a bridge (!<bridge> listen: reads and remembers, never replies)"),
    ("!quit", "stops the running bridge"),
]


def help_report():
    width = max(len(c) for c, _ in COMMANDS)
    bridges = ", ".join(f"!{b}" for b in sorted(BRIDGES)) or "none (each is a bridge_<name> line in settings.txt)"
    return ("[Help] Commands:\n" + "\n".join(f"  {c.ljust(width)}  {d}" for c, d in COMMANDS)
            + f"\nBridges set up: {bridges}")


def two_canons(args):
    """'<a> > <b>' (or ->) as two names, or None."""
    parts = [p.strip() for p in re.split(r"\s*-?>\s*", args.strip(), maxsplit=1)]
    return parts if len(parts) == 2 and all(parts) else None


def move_canon_command(args):
    """!move <canon> > <canon> (or ->). Refused while a bridge runs (it writes into its canon); a dream is stopped."""
    parts = two_canons(args)
    if not parts:
        return "[Move] Usage: !move <canon> > <canon>, e.g. !move Greta > Hound Story. !canon lists the canons."
    if lena_state.bridge_active:
        return f"[Move] {lena_state.bridge_active} is running and writes into its canon. !quit first."
    if lena_state.dream_running:
        request_stop_dream_and_wait()
    try:
        out = move_canon(parts[0], parts[1])
    except ValueError as e:
        return f"[Move] {e}"
    lines = [f"[Move] '{parts[0]}' -> '{parts[1]}': {out['memories']} memories, {out['gists']} gists, "
             f"{out['images']} images, {out['aliases']} name aliases."]
    if out["merged"]:
        lines.append(f"  '{parts[1]}' already had {out['merged']} memories: the two are merged now.")
    lines.append("  Story files are untouched." + (" Undo: !unmove 1." if out["record"] else ""))
    return "\n".join(lines)


def unmove_command(args):
    """!unmove: the moves that can be undone, newest first; !unmove <n>: undo that one (memory_gateway.revert_move)."""
    records = move_records()
    arg = args.strip()
    if not arg:
        if not records:
            return "[Unmove] No moves to undo (records are kept 60 days)."
        lines = ["[Unmove] Moves that can be undone, newest first (!unmove <n> undoes one):"]
        for i, (_name, r) in enumerate(records, 1):
            part = f", what came after {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['since']))}" if r.get("since") else ""
            lines.append(f"  {i}. {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['at']))}  '{r['from']}' -> '{r['to']}'{part}: "
                         f"{len(r['memories'])} memories and gists, {len(r['images'])} images, {len(r['aliases'])} aliases")
        return "\n".join(lines)
    if not arg.isdigit() or not 1 <= int(arg) <= len(records):
        return f"[Unmove] Usage: !unmove lists the moves; !unmove <n> undoes one (1 to {len(records)})." if records \
            else "[Unmove] No moves to undo (records are kept 60 days)."
    if lena_state.bridge_active:
        return f"[Unmove] {lena_state.bridge_active} is running and writes into its canon. !quit first."
    if lena_state.dream_running:
        request_stop_dream_and_wait()
    name, _r = records[int(arg) - 1]
    out = revert_move(name)
    r, b = out["record"], out["back"]
    msg = (f"[Unmove] '{r['from']}' -> '{r['to']}' undone: {b['memories']} memories and gists, {b['images']} images, "
           f"{b['aliases']} aliases back in '{r['from']}'.")
    if out["skipped"]:
        msg += f"\n  {out['skipped']} had changed since the move (moved again or merged) and were left where they are."
    if r.get("since"):
        msg += "\n  The story file is not put back: a game's retconned journal stays in its \"(retconned)\" file."
    return msg


def rename_canon_command(args):
    """!rename <canon> > <name>: the canon and its story file (memory_gateway.rename_canon). Refused while a bridge
    runs (it names its own canons)."""
    parts = two_canons(args)
    if not parts:
        return "[Rename] Usage: !rename <canon> > <new name>, e.g. !rename Hound > Hound Original. !canon lists the canons."
    if lena_state.bridge_active:
        return f"[Rename] {lena_state.bridge_active} is running and names its own canons. !quit first."
    if lena_state.dream_running:
        request_stop_dream_and_wait()
    used = rename_canon(parts[0], parts[1])
    if not used:
        return f"[Rename] No canon named '{parts[0]}'. !canon lists them."
    taken = f" ('{parts[1]}' was taken, so it is '{used}')" if used != parts[1] else ""
    return f"[Rename] '{parts[0]}' is now '{used}'{taken}, story file included."


def stories_command():
    opener = open_on_host(director_helpers.STORIES_DIR)
    where = f"Opened in the file browser ({opener})." if opener else "No file browser available on the host."
    return f"[Stories] {director_helpers.STORIES_DIR}\n{where}"


# ══════════════════════════════════════════════════════════════════════════════
# Flask routes
# ══════════════════════════════════════════════════════════════════════════════

@app.route("/")
def index():
    return HTML


@app.route("/chat", methods=["POST"])
def chat():
    """
    Main chat route — single deterministic workflow with conditional early
    exits (escape command -> long-form/bulk check -> normal pipeline).
    Director Mode is a separate system handled outside this workflow.
    """

    user_message = request.form.get("message", "").strip()
    speaker      = request.form.get("name", "Anonymous").strip()
    canon        = request.form.get("canon", "").strip()
    ghost_writer_mode = request.form.get("ghost_writer", "false").strip().lower() == "true"

    if not user_message:
        return jsonify({"response": "No message provided.", "light": current_light_state()})

    # Any genuine UI send resets the idle-to-dream timer. Pipeline-internal
    # traffic (bridge comments) never reaches this route, so it never resets it —
    # a bridge session running unattended can still get dreamed over.
    reset_idle_timer()

    # ── STEP 2: escape / controller command check — no LLM call ────────────
    if user_message.lower() == "!quit":
        return jsonify({"response": stop_bridge(), "light": current_light_state()})

    # Hardcoded manual dream escape — not surfaced anywhere in the UI, mirrors
    # the bridge command style. Lets you force a dream cycle on demand without
    # waiting on the idle/interval/count gate.
    if user_message.lower() == "!dream":
        if lena_state.dream_running:
            msg = "[Dream] Already running."
        else:
            run_dream()
            msg = "[Dream] Manual dream cycle triggered."
        return jsonify({"response": msg, "light": current_light_state()})

    if user_message.lower() == "!help":
        return jsonify({"response": help_report(), "light": current_light_state()})

    # !move <canon> > <canon>: a whole canon into another. Before the !<bridge> matcher.
    move = re.match(r"^!move\b(.*)$", user_message, re.IGNORECASE | re.DOTALL)
    if move:
        return jsonify({"response": move_canon_command(move.group(1)), "light": current_light_state()})

    unmove = re.match(r"^!unmove\b(.*)$", user_message, re.IGNORECASE | re.DOTALL)
    if unmove:
        return jsonify({"response": unmove_command(unmove.group(1)), "light": current_light_state()})
    rename = re.match(r"^!rename\b(.*)$", user_message, re.IGNORECASE | re.DOTALL)
    if rename:
        return jsonify({"response": rename_canon_command(rename.group(1)), "light": current_light_state()})
    if user_message.lower() in ("!stories", "!story"):
        return jsonify({"response": stories_command(), "light": current_light_state()})

    # !canon (also !canons, !cannon): every canon in memory, with what is in it. Read only; before the !<bridge> matcher.
    if user_message.lower() in ("!canon", "!canons", "!cannon", "!cannons"):
        return jsonify({"response": canon_report(), "light": current_light_state()})

    # Settings commands — handled here, before the generic !<bridge> matcher.
    if user_message.lower() == "!settings":
        return jsonify({"response": open_settings_file(), "light": current_light_state()})
    if user_message.lower() == "!reload":
        return jsonify({"response": reload_settings_command(), "light": current_light_state()})
    if user_message.lower() == "!restart":
        threading.Timer(0.5, restart_process).start()
        return jsonify({"response": "[Restart] Restarting Lena — refresh this page in a few seconds.",
                        "light": current_light_state()})

    bridge_cmd_match = re.match(r'^!(\w+)(?:\s+(listen))?$', user_message, re.IGNORECASE)
    if bridge_cmd_match:
        platform = bridge_cmd_match.group(1).lower()
        mode = "listen" if bridge_cmd_match.group(2) else "full"
        return jsonify({"response": start_bridge(platform, mode, canon), "light": current_light_state()})

    # Bridge is active — block normal chat, return status (soft UI lock).
    # Bridges and dream cycles are allowed to run concurrently with each
    # other regardless of this setting; this flag only controls whether the
    # *user* is still locked out of typing while either is in progress.
    if lena_state.bridge_active and not coprocessing_enabled():
        return jsonify({
            "response": f"[Bridge] {lena_state.bridge_active} is active ({lena_state.bridge_mode} mode). "
                        f"Type !quit to return to normal chat.",
            "light": current_light_state()
        })

    # Dream cycle in progress — when the UI lock is enabled (the default),
    # stop it and wait for confirmed shutdown rather than bailing out with
    # a "try again" message. This is what removes the race that used to
    # produce timeouts when a command landed mid-dream-cycle: the command
    # is held here until dream cycle has actually finished its current
    # item and exited, not until the caller happens to retry after it's
    # done. When coprocessing is explicitly enabled via settings, dream
    # cycle is left running and this request proceeds concurrently with it.
    if lena_state.dream_running and not coprocessing_enabled():
        request_stop_dream_and_wait()

    # Handle uploaded image, if any
    uploaded_image = request.files.get("image")
    image_filename = None
    if uploaded_image and uploaded_image.filename:
        ext = Path(uploaded_image.filename).suffix.lower()
        if ext not in llm_client.SUPPORTED_IMAGE_EXTS:
            print(f"[UPLOAD] Rejected {uploaded_image.filename!r}: unsupported type {ext!r}.")
            return jsonify({
                "response": "[Upload] Only image files are accepted: "
                            + ", ".join(sorted(llm_client.SUPPORTED_IMAGE_EXTS)) + ".",
                "light": current_light_state(),
            })
        image_filename = f"{int(time.time())}_{uuid.uuid4().hex[:8]}{ext}"
        IMAGES_DIR.mkdir(exist_ok=True)
        uploaded_image.save(str(IMAGES_DIR / image_filename))

    labeled_message = f"{speaker} said: {user_message}"

    # Director mode bail-out
    if not ghost_writer_mode and lena_state.director_state != "idle":
        reset_director_state("switched to normal chat")

    # Director mode bail-out on bridge command
    is_bridge_command = (
        user_message.lower() == "!quit"
        or re.match(r'^!(\w+)(?:\s+(listen))?$', user_message, re.IGNORECASE)
    )
    if is_bridge_command and lena_state.director_state != "idle":
        reset_director_state("bridge command")

    # Director mode branch
    if ghost_writer_mode:
        return jsonify(director_turn(user_message, speaker, canon))

    # ── STEP 3: long-form / bulk-ingestion check (server-side threshold) ───
    if len(user_message) > long_form_threshold():
        print(f"[LISTEN] Large input detected ({len(user_message)} chars)")
        ai_response, image_job = handle_bulk_ingestion(user_message, speaker, image_filename, canon)
        response_payload = {"response": ai_response, "light": current_light_state()}
        if image_job:
            response_payload["image_pending"] = start_image_job(image_job)
        return jsonify(response_payload)

    # ── NORMAL MODE: the single conversational pipeline ─────────────────────
    print(f"[CHAT] {speaker}: {user_message[:60]}")
    ai_response, image_job, gated_out = run_conversational_pipeline(
        user_message, speaker, canon=canon, image_filename=image_filename,
        include_short_term_context=True,
    )

    if gated_out:
        # Recorded (seeded inside the pipeline), but nothing warranted a reply.
        return jsonify({"response": "", "light": current_light_state()})

    response_payload = {"response": ai_response, "light": current_light_state()}
    if image_job:
        response_payload["image_pending"] = start_image_job(image_job)

    return jsonify(response_payload)


@app.route("/image/result/<token>")
def image_result(token):
    """Polled by the UI after a reply; reports the post-reply image gate."""
    with lena_state.IMAGE_JOBS_LOCK:
        job = lena_state.IMAGE_JOBS.get(token)
        if job is None:
            return jsonify({"status": "done", "image": None})
        return jsonify({"status": job["status"], "image": job["image"]})


@app.route("/dream/manual", methods=["POST"])
def dream_manual():
    """Trigger a manual dream cycle."""
    if lena_state.dream_running:
        return jsonify({"status": "already running"})
    run_dream()
    return jsonify({"status": "started"})


@app.route("/dream/status", methods=["GET"])
def dream_status():
    """Poll dream cycle status."""
    return jsonify({"running": lena_state.dream_running})


@app.route("/director/story", methods=["GET"])
def director_story():
    """
    Fetch the story tail for the current canon, plus the FULL story text
    for the human-facing display. Also kicks an async pacing re-grade —
    this is the "cold entry" trigger: fired the moment the Ghost Writer
    toggle goes on and the front end asks for the baseline, so the grade
    is warm by the time the first message goes out rather than waiting
    for a commit that hasn't happened yet this session.

    Two separate fields on purpose, not one switched by size: "story" is
    the same tail (director_tail_paragraphs-bounded, DIRECTOR_TAIL_CHAR_CAP-
    capped) that's fed to Lena as context elsewhere in this file — kept
    as-is so anything relying on that shape doesn't change. "full_story"
    is the entire canon file, unbounded, for the Director Mode baseline
    view — James reading the whole thing shouldn't be limited by
    whatever window size Lena's currently tuned to reason over; those are
    two different concerns (what she needs in context vs. what he wants
    to see) that happened to share one field before this.
    """
    canon = request.args.get("canon", "").strip()
    tail_n = int(SETTINGS["director_tail_paragraphs"])
    tail = director_helpers.get_story_tail_paragraphs(canon, n=tail_n)
    full_story = director_helpers.read_story_full(canon)
    director_helpers.grade_story_pacing_async(canon, tail_n=tail_n)
    return jsonify({"story": tail, "full_story": full_story})


@app.route("/director/dossier", methods=["POST"])
def director_dossier():
    """
    On-demand entity/dossier creation (design doc §6) — the Director Mode
    attachment-button flow. The button's icon-swap while in Director Mode,
    and reading the adjacent text box's current contents, are frontend
    concerns; this route is the seam the frontend calls into once the
    button is pressed.

    Body: {"name": "<text currently in the adjacent text box>",
           "canon": "<current canon-input value, may be blank>"}.

    canon is required here, not optional plumbing: without it,
    create_or_update_dossier_on_demand() and find_gist_mem_ref() have no
    way to tell this canon's gist apart from a same-named entity's gist
    in a different canon (or a canon-less one), and any gist founded here
    would go untagged and become invisible to this canon's own recall.

    Deterministic at this level, no LLM judgment on whether to act: if
    the text fails is_valid_entity_name() (empty, or "anomalous input" —
    too long, contains a newline), responds asking the frontend to prompt
    for a name instead of touching the DB at all. Otherwise starts
    director_helpers.create_or_update_dossier_on_demand() — a full rebuild
    of the gist and the dossier — in a background thread and answers at
    once with {"status": "running", "job": id}; the page polls
    /director/dossier/status. A rebuild takes minutes (several large-model
    calls with thinking), longer than a browser should be left waiting on
    one request. Pressing the button again for a character whose rebuild
    is still running joins that job instead of starting a second one.
    """
    body = request.json or {}
    return jsonify(start_dossier_rebuild(body.get("name", ""), body.get("canon", "").strip()))


@app.route("/director/dossier/status")
def director_dossier_status():
    """Progress of a dossier rebuild started by /director/dossier: the stage while running, then its result."""
    return jsonify(dossier_rebuild_status(request.args.get("job", "")))


@app.route("/director/reset", methods=["POST"])
def director_reset():
    """
    Fired by the front end the moment the Ghost Writer toggle is switched
    off. This is the actual fix for the mode-switch leak: the /chat bail-out
    only clears state when the *next* message arrives, so toggling off and
    back on with no message in between left the old draft/state sitting in
    the globals untouched. This gives the toggle itself a way to clear it
    immediately, independent of whether a message ever gets sent.
    """
    reset_director_state("front-end toggle-off")
    return jsonify({"ok": True})


@app.route("/shutdown", methods=["POST"])
def shutdown_route():
    """Shutdown with optional final dream cycle."""
    do_dream = request.form.get("dream", "false").strip().lower() == "true"
    if do_dream:
        run_dream_sync()
    print("[SHUTDOWN] Exiting.")
    def _kill():
        time.sleep(0.5)
        os.kill(os.getpid(), 9)
    threading.Thread(target=_kill, daemon=True).start()
    return jsonify({"status": "shutting down"})


@app.route("/images/<filename>")
def serve_image(filename):
    """Serve stored images."""
    return send_from_directory(IMAGES_DIR, filename)


# ══════════════════════════════════════════════════════════════════════════════
# Startup
# ══════════════════════════════════════════════════════════════════════════════

def main():
    # Must happen before anything else touches MEM.db.
    ensure_wal_mode()

    load_settings()

    # Everything printed from here on is also kept in CONSOLE.txt (unless log_files = false), for runs without a console.
    consolelog.install(ROOT / "CONSOLE.txt", logs_enabled)

    config_report()

    # Create MEM.db if it is missing, add any missing tables/columns, run one-time upgrades. Once per start.
    try:
        import db_setup
        db_setup.run()
    except Exception as e:
        print(f"[WARNING] Database setup failed: {e}")

    print("[INFO] Checking memory scripts...")
    check_memory_scripts()
    if not lena_state.memory_scripts_ok:
        print("[INFO] Memory system unavailable — amnesia fallback active.")

    if not llm_client.is_backend_alive():
        print("[WARN] LLM backend not responding.")
        print("[WARN] Make sure your inference server is running before typing.")

    # Starts the idle-to-dream timer.
    reset_idle_timer()

    try:
        flask_port = int(SETTINGS["flask_port"])
    except ValueError:
        print(f"[WARNING] flask_port {SETTINGS['flask_port']!r} is not a port number. Using 5000.")
        flask_port = 5000
    url = f"http://localhost:{flask_port}"
    print(f"[INFO] Starting chat UI at {url}")
    if not os.environ.pop("LENA_RESTARTED", None):
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    app.run(host="0.0.0.0", port=flask_port, debug=False)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[INFO] Shutting down.")
