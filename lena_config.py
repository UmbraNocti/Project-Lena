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
lena_config.py: the paths, settings and fixed text every other part of Lena reads.

Moved out of controller.py. SETTINGS and BRIDGES are single dicts that load_settings() changes in place, so
importing them by name is safe; nothing here is ever rebound. The settings file is settings.txt.
"""

import os
import sys
import shutil
import subprocess
from pathlib import Path

import llm_client

# ── Paths ────────────────────────────────────────────────────────────────────
ROOT = Path(__file__).parent.resolve()
PROMPTS_DIR = ROOT / "prompts"
LOG_FILE = ROOT / "LOG.txt"
SETTINGS_FILE = ROOT / "settings.txt"
# NOTE: confirm this matches the actual DB_PATH used in dream.py/recall.py/seed.py.
DB_PATH = ROOT / "MEM.db"

# ── Defaults (overridden by settings.txt) ────────────────────────────────────
SETTINGS = {
    "flask_port":       "5000",
    "listening_mode_char_threshold": "2000",
    "director_tail_paragraphs": "6",
    "director_tail_chars": "10000",
    "idle_dream_check_seconds": "1800",
    "dream_min_interval_seconds": "7200",
    "dream_min_new_memories": "20",
    "lock_ui_during_processing": "true",
    "log_files": "true",                             # LOG.txt (every exchange) and CONSOLE.txt (the terminal); false = write neither
    "director_classifier_mode": "shadow",            # shadow | live
    "director_classifier_min_confidence": "0.90",
}

SETTINGS_DEFAULTS = dict(SETTINGS)   # restored on !reload so removed keys don't linger

BRIDGES = {}

# Every prompt file the code loads. Checked at startup and on !reload so a
# missing or misnamed file is reported once up front instead of silently
# degrading the feature that needs it.
REQUIRED_PROMPTS = (
    "system.txt", "reply_gate.txt", "persona_gist_prompt.txt", "amnesia_help.txt",
    "temporal_anchor_prompt.txt", "image_gate_prompt.txt", "image_description_prompt.txt",
    "bulk_extraction_prompt.txt",
    "dream_derive_prompt.txt", "dream_gist_prompt.txt", "dream_compress_prompt.txt", "dream_gist_judge.txt",
    "director_prompt.txt", "director_action_prompt.txt", "director_dialogue_prompt.txt",
    "director_scene_prompt.txt", "director_dialogue_formatter.txt",
    "director_revision_prompt.txt", "director_pacing_prompt.txt",
    "director_classifier_q0.txt", "director_classifier_q1.txt",
    "director_classifier_q2.txt", "director_classifier_q3.txt",
    "action_resolver.txt", "scene_time_resolver.txt",
    "dossier_change_classifier.txt", "dossier_field_patch.txt",
    "dossier_new_entity_scan.txt", "dossier_stub_gist.txt",
    "rimworld_journal_prompt.txt",
)

AMNESIA_MEMORY = (
    "It seems your memory system is not working. "
    "You have amnesia and should be uncertain of anything not present in this context window."
)

IMAGES_DIR = ROOT / "images"
# STORIES_DIR, STORY_SEPARATOR, and DIRECTOR_TAIL_CHAR_CAP now live in
# director_helpers.py — this file reaches DIRECTOR_TAIL_CHAR_CAP via
# director_helpers.<name> where it needs it.
# Hard backstop only (~4 chars/token) — the practical size controls are
# settings.txt's director_tail_paragraphs (tail text) and the DB's own
# density (recall output). This just prevents it from running away.
DIRECTOR_MEMORY_CHAR_CAP = 10000   # the chat budget; the other half of Director's context is the rolling story tail

# Recall sizing. Conversation makes ONE deterministic recall pass (see run_conversational_pipeline);
# the reply gate reads the first RECALL_GATE_CHARS of it. Director revision still uses the smaller budget.
RECALL_CHARS = 10000
RECALL_GATE_CHARS = 4000

# Director Mode — input classifier routing
# DIRECTOR_FALLBACK_TYPE moved to director_helpers.py (its only use site).
DIRECTOR_INPUT_TYPES = ("DIALOGUE", "ACTION", "DIRECTION", "SCENE", "PROSE")

# Output caps. Generous on purpose. They were sized when Director calls ran with thinking on and a
# reasoning model spent part of the cap before writing a word; settings.txt now pins thinking off
# (see the "thinking" setting), so there is headroom to spare. The prompts, not these caps, set length.
DIRECTOR_MAX_TOKENS = {
    "DIALOGUE":  2048,
    "ACTION":    2048,
    "SCENE":     4096,
    "DIRECTION": 4096,
}
DIRECTOR_REVISION_MAX_TOKENS = 4096
JOURNAL_MAX_TOKENS = 1500   # a RimWorld journal entry is 150 to 300 words
CHAT_MAX_TOKENS = 4096

# Commit/retry gating lives in director_helpers.classify_director_command()
# (DirectorCommands table in MEM.db — edit phrases there).

# Pacing gate — read-only grade of the current story window, cached inside
# director_helpers.py and refreshed async (after commit, and on cold entry
# into director mode). Never blocks generation; a still-running or failed
# grade reads as BALANCED (fail-quiet), since it's advisory, not a gate.
# DIRECTOR_PACING_LABELS moved to director_helpers.py, its only use site.

# Seed convention: the literal AI-side placeholder meaning "no response generated"
NULL_RESPONSE_TOKEN = "NULL"

# Bulk ingestion (long-form / listening mode)
BULK_EXTRACTION_CHAR_CAP = 6000
LISTENING_ACK_MESSAGE = "Got it — I've received all of that."

# Notes that let the model explain a problem it can still talk about. When the model itself cannot be
# reached, llm_client.describe_failure() writes the message instead.
DEGRADED_MEMORY_NOTE = (
    "Note about your memory this turn: {problems}. Recall still worked on keyword handles, so your memory is "
    "reduced, not gone. Mention this if the user asks about your memory or seems to expect something you don't "
    "recall; the fix is to start the embedding server named in embedding_backend in settings.txt (or clear that "
    "setting to run on handles alone), then type !reload."
)
NO_VISION_NOTE = (
    "The user attached an image this turn. You are not vision-capable right now, so you cannot see it; it has been "
    "saved to memory with this conversation and will be described once a vision model is active."
)
VISION_FAILED_NOTE = (
    "The user attached an image this turn, but sending it to your vision model failed ({error}), so you cannot "
    "see it. Tell them plainly, and suggest checking that the model server was started with its vision "
    "projector (--mmproj) and that the right <tier>_vision flag is set in settings.txt."
)
EMPTY_REPLY_MESSAGE = (
    "[Lena] My language model answered with nothing. If it is a thinking model, it may have spent its whole "
    "token budget thinking; otherwise its console should say what went wrong. Your message is saved — try again."
)


EMPTY_DRAFT_MESSAGE = EMPTY_REPLY_MESSAGE.replace("Your message is saved", "Nothing was written")

# Close bridges (game bridges, BridgeServices): every prompt keeps NOW (the game's note) apart from MEMORY (recall and
# the story so far), so recalled things are never told as happening now.
GAME_MEMORY_OPEN = ("[MEMORY: from before now. Recalled from Lena's memory of this story: these things already happened, "
                    "some long ago. They may be remembered or compared, never told as happening now.]")
GAME_MEMORY_CLOSE = "[/MEMORY]"
GAME_STORY_OPEN = "[MEMORY: the story so far, most recent text. Already written; continue from it, do not repeat it.]"

DEFAULT_BULK_EXTRACTION_PROMPT = (
    "You have received a bulk import from the user — a large block of pasted "
    "text that has already been saved to memory in full.\n\n"
    "Given the text below, determine whether it contains a question, request, "
    "decision, instruction, or actionable/conversational statement that "
    "warrants a response.\n\n"
    "If there is nothing requiring a response, output exactly:\nNO\n\n"
    "Otherwise, output only a concise, faithful representation of what the "
    "user wants a response to. Do not answer it. Do not summarize the whole "
    "import. Extract only the part that needs a reply."
)

LISTENING_WARNING = (
    "WARNING, USER INPUT UNUSUALLY LARGE TEXT. IT IS SAVED BUT THAT WAS A LOT TO REMEMBER ALL AT ONCE. "
    "If your response doesn't seem to land, the user may want to restate or narrow their question."
)



def load_settings():
    SETTINGS.update(SETTINGS_DEFAULTS)
    BRIDGES.clear()
    if not SETTINGS_FILE.exists():
        print("[WARNING] No settings.txt found, using defaults.")
        return
    with open(SETTINGS_FILE) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, _, val = line.partition("=")
                key = key.strip()
                val = llm_client.parse_setting_value(val)
                if key in SETTINGS:
                    SETTINGS[key] = val
                elif key.startswith("bridge_"):
                    platform = key[len("bridge_"):].strip().lower()
                    if platform and val:
                        BRIDGES[platform] = val
    print(f"[INFO] Settings loaded from {SETTINGS_FILE}")
    if BRIDGES:
        print(f"[INFO] Bridges configured: {', '.join(BRIDGES.keys())}")



def check_prompt_files():
    """Returns the names of any REQUIRED_PROMPTS missing from prompts/."""
    return [name for name in REQUIRED_PROMPTS if not (PROMPTS_DIR / name).is_file()]



def config_report():
    """Startup/reload sanity check: prints every problem and note, returns
    them as chat-friendly lines."""
    problems, notes = llm_client.startup_report()
    for name in check_prompt_files():
        problems.append(f"Missing prompt file: prompts/{name}")
    for line in problems:
        print(f"[CONFIG][WARNING] {line}")
    for line in notes:
        print(f"[CONFIG] {line}")
    return problems, notes



def open_on_host(path):
    """Opens a file or a folder with the host machine's default app (editor, file browser). Returns the opener's
    name, or None when the host has none (a headless machine)."""
    if sys.platform.startswith("win"):
        try:
            os.startfile(str(path))   # noqa: attribute only exists on Windows
            return "startfile"
        except Exception as e:
            print(f"[OPEN] Could not open {path}: {e}")
            return None
    cmd = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
    if not cmd:
        return None
    try:
        subprocess.Popen([cmd, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return cmd
    except Exception as e:
        print(f"[OPEN] Could not open {path}: {e}")
        return None


def open_settings_file():
    """Opens settings.txt in the host machine's default editor, if it has one."""
    opener = open_on_host(SETTINGS_FILE)
    where = f"Opened in the host's default editor ({opener})." if opener else "No desktop editor available on the host."
    return (f"[Settings] {SETTINGS_FILE}\n{where} After saving, type !reload to apply "
            f"changes, or !restart for changes that need it (flask_port, bridge scripts).")



def reload_settings_command():
    """!reload — re-reads settings.txt for the controller and llm_client."""
    load_settings()
    llm_client.reload_settings()
    problems, notes = config_report()
    lines = ["[Settings] Reloaded settings.txt. (flask_port and already-running bridges need !restart.)"]
    lines += [f"WARNING: {p}" for p in problems]
    lines += [f"Note: {n}" for n in notes]
    return "\n".join(lines)



def coprocessing_enabled():
    """True when UI locking during dream/bridge is disabled via settings."""
    return SETTINGS.get("lock_ui_during_processing", "true").strip().lower() == "false"



def logs_enabled():
    """False only when the log_files setting says so; read live, so !reload applies it at once."""
    return SETTINGS.get("log_files", "true").strip().lower() != "false"



def long_form_threshold():
    """Server-side single source of truth for the bulk-ingestion char threshold."""
    try:
        return int(SETTINGS["listening_mode_char_threshold"])
    except (KeyError, ValueError):
        return 2000



def load_prompt_file(filename):
    path = PROMPTS_DIR / filename
    if not path.exists():
        print(f"[WARNING] Missing prompt file: {path}")
        return ""
    return path.read_text(encoding="utf-8").strip()



def load_system_prompt():
    text = load_prompt_file("system.txt")
    if not text:
        print("[WARNING] system.txt is empty or missing — proceeding without system prompt.")
    return text
