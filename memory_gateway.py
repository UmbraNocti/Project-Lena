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
memory_gateway.py: everything that talks to the memory scripts (recall.py, seed.py) and their start-up check.

Moved out of controller.py unchanged. The scripts are loaded fresh from disk on every call (importlib), which is
what lets an edit to recall.py or seed.py take effect on the next message. The one flag the rest of Lena reads,
whether the memory scripts passed the start-up check, is lena_state.memory_scripts_ok.
"""

import importlib.util
import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import director_helpers
import lena_state
from dream_control import activity
import llm_client
from lena_config import AMNESIA_MEMORY, DB_PATH, NULL_RESPONSE_TOKEN, ROOT, load_prompt_file


def ensure_wal_mode():
    """
    Forces WAL journal mode on MEM.db before anything else (recall.py,
    seed.py, dream.py) gets a chance to open it. WAL, once set, is a
    property of the database file itself and persists across every future
    connection — this just guarantees it's set on day one. Must run before
    check_memory_scripts(), since that's the first thing that opens the DB.
    """
    if not DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.close()
        print("[INFO] MEM.db journal mode set to WAL.")
    except Exception as e:
        print(f"[WARNING] Could not set WAL mode on MEM.db: {e}")


def check_memory_scripts():
    required = ["recall.py", "dream.py", "seed.py"]
    missing = [s for s in required if not (ROOT / s).exists()]
    if missing:
        print(f"[WARNING] Memory scripts not found: {', '.join(missing)}")
        print("[WARNING] Falling back to amnesia memory string.")
        lena_state.memory_scripts_ok = False
        return False

    try:
        spec = importlib.util.spec_from_file_location("recall", ROOT / "recall.py")
        recall_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recall_mod)
        if hasattr(recall_mod, "check_connection"):
            ok, msg = recall_mod.check_connection()
            if not ok:
                print(f"[WARNING] SQL connection failed: {msg}")
                lena_state.memory_scripts_ok = False
                return False
    except Exception as e:
        print(f"[WARNING] Could not load recall.py: {e}")
        lena_state.memory_scripts_ok = False
        return False

    print("[INFO] Memory scripts OK.")
    lena_state.memory_scripts_ok = True
    return True


def resolve_temporal_anchor(text, previous=""):
    """Resolve a temporal reference in text (the previous exchange is context). Returns unix epoch or None."""
    if not lena_state.memory_scripts_ok:
        return None
    anchor_path = ROOT / "temporal_anchor.py"
    if not anchor_path.exists():
        print("[WARNING] temporal_anchor.py missing — using the current time as the anchor.")
        return None
    try:
        spec = importlib.util.spec_from_file_location("temporal_anchor", anchor_path)
        anchor_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(anchor_mod)
        return anchor_mod.resolve_anchor(text, previous=previous)
    except Exception as e:
        print(f"[WARNING] temporal_anchor.py error: {e}")
        return None


def get_memories(text, max_chars=None, anchor_time=None, include_images=False, canon=None,
                  return_dossiers=False, max_images=1, speaker=None, problems_out=None, **recall_options):
    """
    Call recall.py and return the memory block string.

    return_dossiers: when True, also returns the list of dossier records
    (one per dossier-carrying entity actually pulled and kept within the
    char budget this call) — used by the post-commit dossier maintenance
    pass so it can review exactly what this turn's generation call saw,
    without re-querying the DB. See director_helpers.run_dossier_maintenance_pass.
    """
    def _empty(note=AMNESIA_MEMORY):
        if include_images and return_dossiers:
            return note, [], []
        if include_images:
            return note, []
        if return_dossiers:
            return note, []
        return note

    if not lena_state.memory_scripts_ok:
        return _empty(amnesia_note(["the memory scripts failed the start-up check (see the console output from when Lena started)"]))
    try:
        spec = importlib.util.spec_from_file_location("recall", ROOT / "recall.py")
        recall_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recall_mod)
        kwargs = {}
        if max_chars is not None:
            kwargs["max_chars"] = max_chars
        if anchor_time is not None:
            kwargs["anchor_time"] = anchor_time
        if canon:
            kwargs["canon"] = canon
        kwargs["include_images"] = include_images
        kwargs["return_dossiers"] = return_dossiers
        kwargs["max_images"] = max_images
        if speaker:
            kwargs["speaker"] = speaker    # recall uses it to find the person's gist and dossier
        kwargs.update(recall_options)      # Director: vector_queries, context_text, exclude_texts, entity_text

        result = recall_mod.recall(text, "", "", **kwargs)
        if problems_out is not None:
            problems_out.extend(getattr(recall_mod, "LAST_PROBLEMS", []))

        if include_images and return_dossiers:
            mem_text, images, dossiers = result
            return (mem_text if mem_text else AMNESIA_MEMORY), images, dossiers
        elif include_images:
            mem_text, images = result
            return (mem_text if mem_text else AMNESIA_MEMORY), images
        elif return_dossiers:
            mem_text, dossiers = result
            return (mem_text if mem_text else AMNESIA_MEMORY), dossiers
        else:
            return result if result else AMNESIA_MEMORY
    except Exception as e:
        if type(e).__name__ == "RecallUnavailable" and e.args and isinstance(e.args[0], list):
            reasons = e.args[0]
        else:
            reasons = [f"recall.py raised {type(e).__name__}: {e}"]
        print(f"[WARNING] Recall unavailable — amnesia mode: {'; '.join(reasons)}")
        return _empty(amnesia_note(reasons))


def amnesia_note(reasons):
    """
    What the model sees instead of memories when recall is broken: the amnesia notice, the troubleshooting
    guide from prompts/amnesia_help.txt, and what actually went wrong, so it can tell the user why it cannot
    remember and what to check.
    """
    help_text = load_prompt_file("amnesia_help.txt")
    parts = [AMNESIA_MEMORY]
    if help_text:
        parts.append(help_text)
    parts.append("What the memory system reported:\n" + "\n".join(f"- {r}" for r in reasons))
    return "\n\n".join(parts)


def note_llm_outage(error):
    """Remembers, once per outage, that the model could not be reached (so Lena can explain it later)."""
    if lena_state.llm_outage_noted or not lena_state.memory_scripts_ok:
        return
    lena_state.llm_outage_noted = True
    why = llm_client.failure_reason(error)[0]
    text = (f"On {datetime.now().strftime('%A, %B %d, %Y at %I:%M %p')} my language model could not be reached "
            f"({why}), so messages were remembered but not answered until it came back.")

    def _run():
        with activity():                                 # a memory write: waits while a single-thread dream runs
            try:
                spec = importlib.util.spec_from_file_location("seed", ROOT / "seed.py")
                seed_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(seed_mod)
                seed_mod.note(text)
            except Exception as e:
                print(f"[WARNING] Could not record the outage: {e}")
    threading.Thread(target=_run, daemon=True).start()


def _do_seed(user_message, ai_response, speaker="Anonymous", image_filename=None, canon=None, document=False, image_tags=None):
    if not lena_state.memory_scripts_ok:
        return
    try:
        spec = importlib.util.spec_from_file_location("seed", ROOT / "seed.py")
        seed_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed_mod)
        if hasattr(seed_mod, "seed"):
            seed_mod.seed(user_message, ai_response, speaker, image_filename, canon, document=document, image_tags=image_tags)
    except Exception as e:
        print(f"[WARNING] seed.py error: {e}")


def run_seed(user_message, ai_response, speaker="Anonymous", image_filename=None, canon=None, document=False, image_tags=None):
    """Fire-and-forget seed. Like every background memory write it goes through dream_control.activity: in
    single-thread mode it waits while Lena dreams, and a dream does not start in the middle of it."""
    if not lena_state.memory_scripts_ok:
        return

    def _run():
        with activity():
            _do_seed(user_message, ai_response, speaker, image_filename, canon, document, image_tags)

    threading.Thread(target=_run, daemon=True).start()


def run_seed_sync(user_message, ai_response, speaker="Anonymous", image_filename=None, canon=None):
    """Blocking seed — used by listening mode."""
    _do_seed(user_message, ai_response, speaker, image_filename, canon)


# One "seed, then dossier pass" at a time. Each is a background thread, and two of them at once (a journal commit
# and an in-character exchange, or two exchanges close together) could both decide the same new person needs a
# dossier and found it twice.
_SEED_AND_DOSSIER = threading.Lock()


def canon_report():
    """
    !canon: every canon in memory, with how much is remembered in it and whether it has a story file, plus open
    memory (no canon). Read only.
    """
    import memory_index
    conn = memory_index.get_connection()
    try:
        rows = conn.execute(
            "SELECT c.CanonID, c.Name, "
            "(SELECT COUNT(*) FROM Memory m WHERE m.CanonID = c.CanonID AND m.RecallCount >= 0), "
            "(SELECT COUNT(*) FROM Memory m WHERE m.CanonID = c.CanonID AND m.RecallCount < 0) "
            "FROM Canons c ORDER BY c.Name COLLATE NOCASE").fetchall()
        open_mem = conn.execute("SELECT COUNT(*) FROM Memory WHERE CanonID IS NULL AND RecallCount >= 0").fetchone()[0]
    finally:
        conn.close()
    if not rows:
        return f"[Canon] No canons yet. Open memory (no canon): {open_mem} memories."
    lines = [f"[Canon] {len(rows)} canon{'s' if len(rows) != 1 else ''}:"]
    for _cid, name, mems, gists in rows:
        path = director_helpers.story_path_for_canon(name)
        story = " · story file" if path is not None and path.exists() else ""
        lines.append(f"  {name}: {mems} memories, {gists} gists{story}")
    lines.append(f"  (open memory, no canon: {open_mem} memories)")
    return "\n".join(lines)


MOVE_RECORD_DAYS = 60       # a move's revert record is kept this long; the dream cycle deletes older ones


def _move_records_dir():
    """data/move_reverts next to the database moves are made in (a test's copy keeps its own)."""
    import memory_index
    return Path(memory_index.DB_PATH).parent / "data" / "move_reverts"


def _set_canon(conn, table, key, ids, to, only_from=None):
    """Sets CanonID = `to` on rows of `table` whose `key` is in `ids` (and whose CanonID is `only_from`, when given),
    in chunks under SQLite's variable limit. Returns how many changed."""
    n, ids = 0, list(ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        marks = ",".join("?" * len(part))
        sql = f"UPDATE OR IGNORE {table} SET CanonID = ? WHERE {key} IN ({marks})"
        args = [to] + part
        if only_from is not None:
            sql += " AND CanonID = ?"
            args.append(only_from)
        n += conn.execute(sql, args).rowcount
    return n


def move_canon_after(canon, since, to_canon, aliases=False):
    """
    Moves what was remembered in `canon` from real time `since` (epoch seconds) on to `to_canon`, created if needed.
    Nothing is deleted: the rows only change canon, so recall in `canon` no longer reaches them (a game bridge uses
    this when an older save is loaded: a retcon; !move uses it from the beginning). Moved:
      - memories (RecallCount >= 0) with OriginTime >= since;
      - images with DateCreated >= since;
      - gists (RecallCount < 0) folded at or after `since`, or whose dossier was updated then (stub gists carry no
        time), whole, with their dossiers (keyed by the gist);
      - aliases=True: the canon's name aliases (where `to_canon` already has one for the same name, it keeps its own);
    and a persona that had adopted a moved gist lets it go (GistRef NULL), so one is adopted again.
    Every move that changes anything leaves a revert record (the IDs it moved; see revert_move), kept
    MOVE_RECORD_DAYS. Runs under the seed-then-dossier lock. Returns counts, "record" (the record's file name) and
    "unspoken": the moved memories with no speaker, oldest first (story text, and also the player's own lines,
    which are stored without a speaker), for the caller to find where its story file is cut.
    """
    import memory_index
    out = {"memories": 0, "gists": 0, "images": 0, "personas": 0, "aliases": 0, "unspoken": [], "record": None}
    with _SEED_AND_DOSSIER:
        conn = memory_index.get_connection()
        try:
            cid = memory_index.canon_id(conn, canon)
            if cid is None:
                return out
            to = memory_index.canon_id(conn, to_canon, create=True)
            conn.execute("BEGIN IMMEDIATE")      # what is listed below is exactly what moves
            gists = [r[0] for r in conn.execute(
                "SELECT m.MemRef FROM Memory m LEFT JOIN Dossiers d ON d.MemRef = m.MemRef "
                "WHERE m.CanonID = ? AND m.RecallCount < 0 AND (m.OriginTime >= ? OR IFNULL(d.UpdatedAt, 0) >= ?)",
                (cid, since, since))]
            out["unspoken"] = [r[0] for r in conn.execute(
                "SELECT Memory FROM Memory WHERE CanonID = ? AND RecallCount >= 0 AND SpeakerID IS NULL AND OriginTime >= ? "
                "ORDER BY OriginTime, MemRef LIMIT 500", (cid, since))]
            mems = [r[0] for r in conn.execute(
                "SELECT MemRef FROM Memory WHERE CanonID = ? AND RecallCount >= 0 AND OriginTime >= ?", (cid, since))]
            images = [r[0] for r in conn.execute(
                "SELECT ImageID FROM Images WHERE CanonID = ? AND DateCreated >= ?", (cid, since))]
            released = []
            for i in range(0, len(gists), 500):
                part = gists[i:i + 500]
                released += conn.execute(f"SELECT PersonaID, GistRef FROM Personas WHERE GistRef IN ({','.join('?' * len(part))})",
                                         part).fetchall()
            alias_rows = [r[0] for r in conn.execute("SELECT rowid FROM Aliases WHERE CanonID = ?", (cid,))] if aliases else []
            out["memories"] = _set_canon(conn, "Memory", "MemRef", mems, to)
            out["gists"] = _set_canon(conn, "Memory", "MemRef", gists, to)
            out["images"] = _set_canon(conn, "Images", "ImageID", images, to)
            for pid, _gist in released:
                conn.execute("UPDATE Personas SET GistRef = NULL WHERE PersonaID = ?", (pid,))
            out["personas"] = len(released)
            moved_aliases = []
            if alias_rows:
                _set_canon(conn, "Aliases", "rowid", alias_rows, to)
                moved_aliases = [r for r in alias_rows
                                 if conn.execute("SELECT CanonID FROM Aliases WHERE rowid = ?", (r,)).fetchone()[0] == to]
            out["aliases"] = len(moved_aliases)
            conn.commit()
        finally:
            conn.close()
        if mems or gists or images or moved_aliases:
            out["record"] = _write_move_record({
                "at": int(time.time()), "since": since, "from": canon.strip(), "to": to_canon.strip(),
                "from_id": cid, "to_id": to, "memories": mems + gists, "images": images, "aliases": moved_aliases,
                "personas": [list(r) for r in released]})
    print(f"[MEMORY] Moved from '{canon}' to '{to_canon}' (since {datetime.fromtimestamp(since):%Y-%m-%d %H:%M:%S}): "
          f"{out['memories']} memories, {out['gists']} gists, {out['images']} images, {out['aliases']} aliases; "
          f"{out['personas']} persona(s) let go." + (f" Revert record: {out['record']}." if out["record"] else ""))
    return out


def _write_move_record(record):
    folder = _move_records_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = datetime.fromtimestamp(record["at"]).strftime("%Y%m%d-%H%M%S")
    path, n = folder / f"{stem}.json", 1
    while path.exists():
        n += 1
        path = folder / f"{stem}-{n}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path.name


def move_records():
    """The kept revert records, newest first: [(file name, record)]. An unreadable file is skipped."""
    folder, out = _move_records_dir(), []
    for path in sorted(folder.glob("*.json"), reverse=True) if folder.exists() else []:
        try:
            out.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def revert_move(name):
    """
    Undoes one recorded move: each row it moved goes back to the canon it came from, but only if it is still in the
    canon it was moved to (anything changed since is left alone, and counted as skipped), and the personas it let go
    of take their gists back unless they adopted another. The record is deleted. Story files are not touched (a
    retcon's cut journal stays in "(retconned).txt"). Returns {"back": {...}, "skipped": n, "record": {...}}.
    """
    import memory_index
    path = _move_records_dir() / name
    rec = json.loads(path.read_text(encoding="utf-8"))
    src, dst = rec["from_id"], rec["to_id"]
    back = {}
    with _SEED_AND_DOSSIER:
        conn = memory_index.get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            back["memories"] = _set_canon(conn, "Memory", "MemRef", rec["memories"], src, only_from=dst)
            back["images"] = _set_canon(conn, "Images", "ImageID", rec["images"], src, only_from=dst)
            back["aliases"] = _set_canon(conn, "Aliases", "rowid", rec["aliases"], src, only_from=dst)
            back["personas"] = sum(conn.execute("UPDATE Personas SET GistRef = ? WHERE PersonaID = ? AND GistRef IS NULL",
                                                (gist, pid)).rowcount for pid, gist in rec["personas"])
            conn.commit()
        finally:
            conn.close()
        path.unlink()
    skipped = (len(rec["memories"]) - back["memories"]) + (len(rec["images"]) - back["images"]) + (len(rec["aliases"]) - back["aliases"])
    print(f"[MEMORY] Reverted the move '{rec['from']}' -> '{rec['to']}' ({name}): {back}; {skipped} row(s) had changed since, left alone.")
    return {"back": back, "skipped": skipped, "record": rec}


def prune_move_records(days=MOVE_RECORD_DAYS):
    """Deletes revert records older than `days` (the dream cycle calls this). Returns how many."""
    cutoff, n = time.time() - days * 86400, 0
    for name, rec in move_records():
        if rec.get("at", 0) < cutoff:
            try:
                (_move_records_dir() / name).unlink()
                n += 1
            except OSError:
                pass
    if n:
        print(f"[MEMORY] {n} move revert record(s) older than {days} days deleted.")
    return n


def move_canon(canon, to_canon):
    """
    !move: everything remembered in `canon` goes to `to_canon`, created if needed; when `to_canon` already holds
    memories the two are merged. It is move_canon_after() from the beginning, aliases included, so it leaves a
    revert record like any move (revert_move, !unmove). The story file is not touched: a canon's story stays its
    own, and what moved is only remembered. Returns move_canon_after()'s counts plus "merged" (memories the
    destination already had). Raises ValueError when there is nothing to move.
    """
    import memory_index
    conn = memory_index.get_connection()
    try:
        cid, to = memory_index.canon_id(conn, canon), memory_index.canon_id(conn, to_canon)
        if cid is None:
            raise ValueError(f"No canon named '{canon.strip()}'. !canon lists them.")
        if cid == to:
            raise ValueError(f"'{canon.strip()}' and '{to_canon.strip()}' are the same canon.")
        merged = conn.execute("SELECT COUNT(*) FROM Memory WHERE CanonID = ? AND RecallCount >= 0",
                              (to,)).fetchone()[0] if to is not None else 0
    finally:
        conn.close()
    out = move_canon_after(canon, 0, to_canon, aliases=True)
    out["merged"] = merged
    return out


def rename_canon(old, new):
    """
    Renames a canon: its one Canons row and its story file. Everything in it keeps belonging to it. When a canon
    named `new` already exists, nothing is merged: "<new> 2" (then 3, ...) is used instead. Returns the name used,
    or "" when `old` is not a canon (nothing to rename). Runs under the seed-then-dossier lock.
    """
    import memory_index
    with _SEED_AND_DOSSIER:
        conn = memory_index.get_connection()
        try:
            cid = memory_index.canon_id(conn, old)
            if cid is None:
                return ""
            name, n = new.strip(), 1
            while True:
                taken = memory_index.canon_id(conn, name)
                if taken is None or taken == cid:
                    break
                n += 1
                name = f"{new.strip()} {n}"
            conn.execute("UPDATE Canons SET Name = ?, NameKey = ? WHERE CanonID = ?", (name, memory_index.canon_key(name), cid))
            conn.commit()
        finally:
            conn.close()
        src, dst = director_helpers.story_path_for_canon(old), director_helpers.story_path_for_canon(name)
        if src is not None and dst is not None and src.exists() and src != dst:
            if dst.exists():
                with open(dst, "a", encoding="utf-8") as f:
                    f.write(director_helpers.STORY_SEPARATOR + src.read_text(encoding="utf-8"))
                src.unlink()
            else:
                src.rename(dst)
    print(f"[MEMORY] Canon '{old}' renamed to '{name}'.")
    return name


def run_spoken_exchange_seed(said, speaker, answer, character, image_filename, canon, dossiers_pulled):
    """
    A game bridge's exchange: `speaker` said something and someone in the story (played by Lena) answered. Both
    lines are remembered as what each of them said: the answer is stored under the character's own name, not as
    Lena's reply. character=None means no one spoke the answer (the world answered: narration), and it is stored
    as plain story text with no speaker. An empty or NULL answer means nothing answered: only `said` is stored.
    Only seeded: game bridges keep no dossiers (RimWorld holds the state, dreams make the person gists; see
    BRIDGES.md). dossiers_pulled is accepted and ignored. One background thread.
    """
    if not lena_state.memory_scripts_ok:
        return
    answered = bool(answer and answer.strip() and answer.strip().upper() != NULL_RESPONSE_TOKEN.upper())

    def _run():
        with activity(), _SEED_AND_DOSSIER:
            tags = None
            if image_filename:
                # A screenshot: tagged like an upload (image_tags.py), the answer read only if a vision model saw it.
                # No follow-up question: the one answering is a character in the story, not Lena.
                import image_tags
                tags, _needs = image_tags.tag_image(f"{speaker} said: {said}", answer if answered else None,
                                                    saw_image=answered and llm_client.vision_mode())
            _do_seed(said, NULL_RESPONSE_TOKEN, speaker, image_filename, canon, image_tags=tags)
            if answered:
                _do_seed(answer, NULL_RESPONSE_TOKEN, character, None, canon)

    threading.Thread(target=_run, daemon=True).start()


def run_seed_then_dossier_maintenance(user_message, ai_response, speaker, image_filename, canon,
                                       dossiers_pulled, committed_text):
    """
    Director Mode commit only. Fire-and-forget, but as ONE background
    thread that seeds synchronously and only then runs the dossier
    maintenance pass — not run_seed() plus a second independent
    fire-and-forget call. run_seed() on its own returns as soon as its
    thread is *launched*, not when seeding actually finishes, so chaining
    a second async call after it would race seed.py's writes for this
    same turn. Calling _do_seed() (the blocking half) directly here
    inside our own thread is what actually guarantees the ordering
    director_helpers.run_dossier_maintenance_pass depends on.
    """
    if not lena_state.memory_scripts_ok:
        return

    def _run():
        with activity(), _SEED_AND_DOSSIER:
            _do_seed(user_message, ai_response, speaker, image_filename, canon)
            director_helpers.run_dossier_maintenance_pass(dossiers_pulled, committed_text, canon)

    threading.Thread(target=_run, daemon=True).start()
