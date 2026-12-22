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
director_session.py: Director Mode (the Ghost Writer): drafting, revising and the recall behind them.

Moved out of controller.py. Director Mode holds one draft at a time in RAM: its state (idle or editing), the draft,
the canon it belongs to, the dossier records pulled while writing it, and any memory warning for the status line.
All of that is in lena_state (director_*). director_turn() is what the chat route calls for a Ghost Writer message;
start_dossier_rebuild() / dossier_rebuild_status() serve the Director's dossier button. The story files, the input
classifier, the resolvers and the dossier maintenance pass are in director_helpers.py.
"""

import threading
import uuid
from datetime import datetime

import memory_index
import director_helpers
import lena_state
import llm_client

from conversation import append_log, build_image_note, clear_short_term
from lena_config import (
    AMNESIA_MEMORY, DIRECTOR_MAX_TOKENS, DIRECTOR_MEMORY_CHAR_CAP, DIRECTOR_REVISION_MAX_TOKENS, EMPTY_DRAFT_MESSAGE,
    IMAGES_DIR, NULL_RESPONSE_TOKEN, SETTINGS, load_prompt_file, load_system_prompt,
)
from dream_control import activity
from memory_gateway import get_memories, run_seed_then_dossier_maintenance


class BackendDown(Exception):
    """Raised by the Director handlers when no draft could be generated; the message is for the user."""


def reset_director_state(reason):
    """
    Central place for dumping any in-progress director draft. Used by the
    mode-switch bail-out, the bridge-command bail-out, and the explicit
    front-end ping (/director/reset) fired when the Ghost Writer toggle is
    switched off — that last one is what actually closes the leak where
    toggling off and back on without an intervening normal-mode message
    left the old draft/state sitting in the globals.
    """
    if lena_state.director_state != "idle":
        print(f"[DIRECTOR] State reset ({reason}) — draft dumped, was in '{lena_state.director_state}'.")
    lena_state.director_state = "idle"
    lena_state.director_draft = None
    lena_state.director_canon = None
    lena_state.director_pulled_dossiers = None


def director_recall(input_text, canon, draft=None, speaking_as=None):
    """
    Director Mode's recall, shared by a new block and a revision (a revision is recalled like a new
    section: the draft plays the part of the newest text, and the note may bring in someone new).

    Uses the chat budget (the other half of the context is the rolling story tail, director_tail_chars), and
    spreads the vector hits over the story instead of asking once:
      new block: (input + end of the latest committed block) -> 2/3 of recall_vector_hits, then the three
                 committed blocks before it, working up the document -> 1/3 each
      revision:  (note + end of the draft) -> 2/3, the note alone -> 1/3, then the two latest committed
                 blocks -> 1/3 each
    The end of the newest text also contributes its rarest handles (context_text). Everyone named in the
    input or the newest text gets their dossier (entity_text). Anything already in the prompt (the raw tail
    paragraphs, the draft) is excluded so nothing is shown twice. No temporal anchor: story time is not
    wall-clock time.

    speaking_as: on the paths written from inside the scene (action, dialogue, scene), the character being played is
    passed as the speaker, so their gist and dossier are always recalled and their gist's handles join the identity
    lane, whether or not the input names them.

    Images: when a vision route exists, recalled images (character pictures, maps, the ship) come back too.
    They are for the model to reason over; Director Mode never shows them to the user.

    Returns (memory_block, dossier_records, warning, image_candidates). On a recall failure the amnesia note
    is NOT returned (it would end up in the prose); memory_block is "" and warning says what happened.
    """
    k = int(memory_index.settings()["recall_vector_hits"])
    tail_k, block_k = max(1, round(k * 2 / 3)), max(1, k // 3)
    full = director_helpers.read_story_full(canon)
    blocks = [b.strip() for b in full.split(director_helpers.STORY_SEPARATOR) if b.strip()] if full.strip() else []
    raw_tail = director_helpers.get_story_tail_chars(canon, chars=int(SETTINGS["director_tail_chars"]))
    newest = draft if draft is not None else (blocks[-1] if blocks else "")
    newest_end = newest[-1500:]
    queries = [(f"{input_text}\n\n{newest_end}".strip(), tail_k)]
    if draft is not None:
        queries.append((input_text, block_k))
        earlier = blocks[-2:]
    else:
        earlier = blocks[-4:-1]
    for blk in reversed(earlier):
        queries.append((blk[-1500:], block_k))
    exclude = [raw_tail] + ([draft] if draft else [])
    vision = llm_client.vision_mode()
    memories, images, dossiers = get_memories(
        input_text, max_chars=DIRECTOR_MEMORY_CHAR_CAP, canon=canon, return_dossiers=True,
        include_images=True, max_images=llm_client.vision_max_images() if vision else 1,
        vector_queries=queries, context_text=newest_end, exclude_texts=exclude,
        entity_text=f"{input_text}\n{newest}", speaker=speaking_as or None,
    )
    images = [c for c in (images or []) if vision and (IMAGES_DIR / c["filename"]).is_file()]
    if not memories or memories.startswith(AMNESIA_MEMORY):
        # get_memories() returns the bare AMNESIA_MEMORY marker for "nothing recalled" (a brand-new canon) and
        # the longer amnesia note only when recall actually failed; only the second deserves a warning.
        warning = None
        if memories and memories.startswith(AMNESIA_MEMORY) and memories != AMNESIA_MEMORY:
            warning = "Memory unavailable — this draft was written without recalled memories (see the console)."
            print(f"[DIRECTOR][WARNING] {warning}")
        return "", dossiers or [], warning, []
    return memories, dossiers or [], None, images


def director_vision(image_candidates):
    """(images to attach, system note) for recalled images in Director Mode — for reasoning only, never shown."""
    if not image_candidates:
        return [], ""
    by_path = {IMAGES_DIR / c["filename"]: c for c in image_candidates}
    allowed = llm_client.filter_images([{"path": p, "recalled": True} for p in by_path])
    if not allowed:
        return [], ""
    print(f"[DIRECTOR] Reasoning over {len(allowed)} recalled image(s): {[str(e['path'].name) for e in allowed]}")
    return allowed, build_image_note(allowed, by_path)


def handle_director_new_block(user_message, speaker, canon=None):
    """
    State one — starting a new story block. Classifies the input into a
    routing branch (DIALOGUE / ACTION / DIRECTION / SCENE / PROSE), then
    dispatches to branch-specific prompting. Memory assembly — one combined
    recall pass (user input + tail block) plus the raw literal tail — is
    shared by every generating branch; PROSE alone skips both retrieval and
    generation entirely. ACTION and SCENE each additionally run one resolver
    on the raw tail block directly, ahead of the shared recall pass — outcome
    for ACTION, in-world duration for SCENE. Both are advisory and per-turn;
    neither is persisted anywhere.

    speaking_as is currently just `speaker` — kept as a separate local name
    so branch logic reads clearly and doesn't assume the two will always
    be identical if that changes later.
    """
    clear_short_term()
    lena_state.director_pulled_dossiers = []
    lena_state.director_memory_warning = None
    speaking_as = speaker
    labeled_message = f"{speaker} said: {user_message}"

    print(f"[DIRECTOR] New block — input from {speaker!r}: {user_message!r}")

    input_type = director_helpers.classify_director_input(
        user_message, speaking_as,
        mode=SETTINGS["director_classifier_mode"].strip().lower(),
        min_confidence=float(SETTINGS["director_classifier_min_confidence"]),
    )

    if input_type == "PROSE":
        # User-authored material — no generation call, straight to revision.
        return user_message

    # Tail block, capped as a hard backstop — the ACTION and SCENE resolvers'
    # context (recall builds its own queries, see director_recall). Settings'
    # director_tail_paragraphs is the practical size control on the story
    # side; this slice is just insurance against an oversized commit.
    tail_block = director_helpers.get_story_tail_block(canon)
    tail_for_context = tail_block[-director_helpers.DIRECTOR_TAIL_CHAR_CAP:] if tail_block else ""

    if input_type == "ACTION":
        # Resolver needs "what's true right now" — raw scene state — not
        # associative/compressed gist memories, which is exactly what
        # gists would blur away. Also avoids prefilling the full recall
        # blob twice (once for the resolver, once for generation).
        outcome_label, outcome_justification = director_helpers.resolve_action(user_message, speaking_as, tail_for_context)
    elif input_type == "SCENE":
        # Same reasoning, same window, smaller slice: how much in-world time a
        # beat covers is a question about the literal scene on the page, not
        # about associative gists. See DIRECTOR_TIME_CONTEXT_CHARS for why this
        # one gets less of the tail than the outcome resolver above.
        time_label, time_justification = director_helpers.resolve_scene_time(
            user_message, tail_for_context[-director_helpers.DIRECTOR_TIME_CONTEXT_CHARS:])

    # Recall: input + newest story text, vector hits spread over the story, dossiers of everyone named,
    # nothing that is already in the raw tail below. See director_recall().
    in_scene = input_type in ("ACTION", "DIALOGUE", "SCENE")      # the character being played matters there, not for direction
    recalled_memories, pulled_dossiers, warning, image_candidates = director_recall(
        user_message, canon, speaking_as=speaking_as if in_scene else None)
    lena_state.director_pulled_dossiers = pulled_dossiers
    lena_state.director_memory_warning = warning
    vision_images, image_note = director_vision(image_candidates)

    # Raw tail text (literal prose, not recall)
    raw_tail = director_helpers.get_story_tail_chars(canon, chars=int(SETTINGS["director_tail_chars"]))

    memory_blob = ""
    if recalled_memories:
        memory_blob += f"{recalled_memories}\n\n"
    if raw_tail:
        memory_blob += f"[CURRENT STORY, MOST RECENT TEXT]\n{raw_tail}\n[/CURRENT STORY]"

    user_content = labeled_message

    if input_type == "ACTION":
        system_prompt = load_prompt_file("director_action_prompt.txt") or load_system_prompt()
        user_content = (
            f"{labeled_message}\n\n"
            f"Established outcome: {outcome_label} — {outcome_justification}"
        )
    elif input_type == "DIALOGUE":
        system_prompt = load_prompt_file("director_dialogue_prompt.txt") or load_system_prompt()
        # Format the dialogue first, independently of generation
        dialogue_formatted = director_helpers.format_dialogue(user_message, raw_tail or "", speaking_as)
        # The formatted line is prepended to this call's output further down, so
        # the generation pass is told not to re-render it. Show it the text it is
        # being told not to repeat — otherwise that instruction is about prose
        # the model cannot see, which is the one thing it cannot comply with.
        user_content = (
            f"{labeled_message}\n\n"
            f"Already written, immediately above your text:\n{dialogue_formatted}"
        )
    elif input_type == "SCENE":
        system_prompt = load_prompt_file("director_scene_prompt.txt") or load_system_prompt()
        time_note = f"{time_label} — {time_justification}" if time_justification else time_label
        user_content = (
            f"{labeled_message}\n\n"
            f"Time this beat covers: {time_note}"
        )
    else:  # DIRECTION — existing default behavior
        system_prompt = load_prompt_file("director_prompt.txt") or load_system_prompt()

    now = datetime.now().strftime("%A, %B %d, %Y - %I:%M %p")
    system_content = system_prompt if system_prompt else "You are a helpful AI assistant."
    system_content += f"\n\nCurrent date and time: {now}"
    if memory_blob:
        system_content += f"\n\n{memory_blob}"
    if image_note:
        system_content += f"\n\n{image_note}"

    # Pacing note — silent when BALANCED so it adds no noise to the common
    # case. get_pacing_state() reads a cached async grade (see
    # director_helpers.grade_story_pacing); never blocks, never triggers a call.
    pacing_state = director_helpers.get_pacing_state()
    print(f"[DIRECTOR] Pacing state at generation time: {pacing_state}")
    if pacing_state == "STALLED":
        system_content += (
            "\n\nPacing note: the recent story has been holding in place for a "
            "while. This beat should land something — a new detail, reaction, "
            "or development — rather than another beat of stasis."
        )
    elif pacing_state == "FAST":
        system_content += (
            "\n\nPacing note: the recent story has been moving quickly through "
            "developments. This beat can afford to breathe rather than "
            "introduce another escalation."
        )

    messages = [{"role": "system", "content": system_content}]
    messages.append({"role": "user", "content": user_content})

    try:
        generation_result = llm_client.get_completion(
            messages=messages,
            max_tokens=DIRECTOR_MAX_TOKENS[input_type],
            temperature=0.7,
            timeout=180,
            preferred_tier="large",
            images=vision_images or None,
        )
    except Exception as e:
        raise BackendDown(llm_client.describe_failure(e, saved=False))
    if not generation_result.strip():
        raise BackendDown(EMPTY_DRAFT_MESSAGE)
    # For DIALOGUE, prepend the formatted dialogue to the generation's scene/reaction
    if input_type == "DIALOGUE":
        return f"{dialogue_formatted}\n\n{generation_result}"
    return generation_result


def _director_payload(state):
    """The 'director' part of a /chat reply; carries a memory warning for the status line when recall failed."""
    payload = {"state": state}
    if lena_state.director_memory_warning:
        payload["warning"] = lena_state.director_memory_warning
    return payload


def handle_director_revision(user_message, current_draft, speaker, canon=None):
    """
    State two+ — editing a draft already held in RAM. Recalled like a new section (see director_recall):
    the note and the draft both shape recall, so an edit that brings in someone new brings their memories
    and dossier with it. Dossiers pulled here join the turn's list for the commit-time maintenance pass.
    """
    print(f"[DIRECTOR] Revision note from {speaker!r}: {user_message!r}")
    memories, dossiers, lena_state.director_memory_warning, image_candidates = director_recall(user_message, canon, draft=current_draft)
    vision_images, image_note = director_vision(image_candidates)
    known = {d["mem_ref"] for d in (lena_state.director_pulled_dossiers or [])}
    lena_state.director_pulled_dossiers = (lena_state.director_pulled_dossiers or []) + [d for d in dossiers if d["mem_ref"] not in known]

    revision_prompt = load_prompt_file("director_revision_prompt.txt")
    if not revision_prompt:
        revision_prompt = (
            "You are revising an existing piece of creative writing. "
            "The text below is the CURRENT DRAFT, not something you are "
            "continuing — it is complete as far as content goes. The user "
            "will give you a note describing what to change. Apply only "
            "what the note asks for. Preserve every other sentence, "
            "detail, and piece of phrasing exactly as written. Do not "
            "regenerate the passage from scratch, do not add commentary "
            "or preamble, and do not wrap your reply in quotes or labels — "
            "output only the full revised draft."
        )

    now = datetime.now().strftime("%A, %B %d, %Y - %I:%M %p")
    system_content = f"{revision_prompt}\n\nCurrent date and time: {now}"
    if memories:
        system_content += f"\n\n{memories}"
    if image_note:
        system_content += f"\n\n{image_note}"

    labeled_message = (
        f"CURRENT DRAFT:\n{current_draft}\n\n"
        f"---\n"
        f"{speaker}'s revision note: {user_message}"
    )

    messages = [
        {"role": "system", "content": system_content},
        {"role": "user",   "content": labeled_message},
    ]

    try:
        revised = llm_client.get_completion(
            messages=messages,
            max_tokens=DIRECTOR_REVISION_MAX_TOKENS,
            temperature=0.7,
            timeout=180,
            preferred_tier="large",
            images=vision_images or None,
        )
    except Exception as e:
        raise BackendDown(llm_client.describe_failure(e, saved=False))
    if not revised.strip():
        raise BackendDown(EMPTY_DRAFT_MESSAGE)
    return revised



def director_turn(user_message, speaker, canon):
    """
    One message sent with the Ghost Writer toggle on: starts a new block, scraps or commits the draft, or
    revises it, according to the state in lena_state. Returns the JSON-able body for /chat's reply.
    This is the Director branch that used to sit inside the chat route, moved here as it was.
    """
    labeled_message = f"{speaker} said: {user_message}"
    if lena_state.director_state == "idle":
        # Every story lives in a canon-named file; there is no default story.
        if not director_helpers.normalize_canon(canon):
            msg = ("[Director] Director Mode needs a Canon. Type the story's name "
                   "in the Canon box (letters, numbers, spaces, - and _) and try again.")
            return {"response": msg, "director": {"state": "reset"}}
        lena_state.director_canon = canon
        try:
            ai_response = handle_director_new_block(user_message, speaker, lena_state.director_canon)
        except BackendDown as e:
            print(f"[DIRECTOR][WARNING] No draft generated: {e}")
            reset_director_state("no draft generated")
            append_log(labeled_message, str(e))
            return {"response": str(e), "director": {"state": "error", "warning": str(e)}}
        lena_state.director_draft = ai_response
        lena_state.director_state = "editing"
        append_log(labeled_message, ai_response)
        return {"response": ai_response, "director": _director_payload("draft")}

    # Deterministic command gate (DirectorCommands table in MEM.db):
    # RETRY scraps the draft with no memory write, COMMIT saves it,
    # anything else is a revision instruction. No LLM call.
    command = director_helpers.classify_director_command(user_message)
    if command == "RETRY":
        print(f"[DIRECTOR] Retry command matched in {user_message!r} — discarding draft.")
        reset_director_state("retry phrase")
        confirm_msg = "[Director] Draft discarded — go ahead and type your next attempt."
        append_log(labeled_message, confirm_msg)
        return {"response": confirm_msg, "director": {"state": "reset"}}

    if command == "COMMIT":
        commit_text = lena_state.director_draft
        director_helpers.commit_story_block(lena_state.director_canon, commit_text)
        # no speaker: the committed story is just the story, attributed to nobody
        run_seed_then_dossier_maintenance(
            commit_text, NULL_RESPONSE_TOKEN, None, None, lena_state.director_canon,
            lena_state.director_pulled_dossiers, commit_text,
        )
        story_name = director_helpers.normalize_canon(lena_state.director_canon)
        confirm_msg = f"[Director] Committed to stories/{story_name}.txt ({len(commit_text)} chars)."
        append_log(labeled_message, confirm_msg)
        # Kick pacing re-grade now, in the dead time while the user
        # reads the confirmation — canon captured before the reset
        # below clears director_canon.
        director_helpers.grade_story_pacing_async(
            lena_state.director_canon, tail_n=int(SETTINGS["director_tail_paragraphs"]),
        )
        reset_director_state("committed")
        clear_short_term()
        return {"response": confirm_msg, "director": {"state": "committed"}}

    try:
        ai_response = handle_director_revision(user_message, lena_state.director_draft, speaker, lena_state.director_canon)
    except BackendDown as e:
        print(f"[DIRECTOR][WARNING] Revision not generated, draft kept: {e}")
        append_log(labeled_message, str(e))
        return {"response": str(e), "director": {"state": "error", "warning": str(e)}}
    lena_state.director_draft = ai_response
    append_log(labeled_message, ai_response)
    return {"response": ai_response, "director": _director_payload("draft")}


def start_dossier_rebuild(name, canon):
    """
    The body of /director/dossier (the Director button that forms a dossier and gist for a character). Returns the
    JSON-able answer: need_name, or running with the job id the page polls (see dossier_rebuild_status). The rebuild
    runs in a background thread; pressing the button again for a character whose rebuild is still running joins
    that job instead of starting a second one. The jobs live in lena_state.
    """
    if not director_helpers.is_valid_entity_name(name):
        return {
            "status": "need_name",
            "prompt": "What character would you like to form a dossier/gist for?",
        }
    key = (name.strip().upper(), canon.lower())
    with lena_state.dossier_jobs_lock:
        for jid, job in lena_state.dossier_jobs.items():
            if job["key"] == key and job["status"] == "running":
                return {"status": "running", "job": jid, "stage": job["stage"]}
        jid = uuid.uuid4().hex[:12]
        job = lena_state.dossier_jobs[jid] = {"key": key, "status": "running", "stage": "Starting dossier rebuild...", "result": None}

    def progress(msg):
        job["stage"] = msg

    def work():
        try:
            with activity(person=True):                  # the user's own button: like a chat, it stops a dream
                result = director_helpers.create_or_update_dossier_on_demand(name.strip(), canon, progress=progress)
        except Exception as e:
            print(f"[DOSSIER] Rebuild for {name.strip()!r} failed: {e}")
            result = {"status": "error", "reason": f"Dossier rebuild failed: {e}"}
        job["result"] = result
        job["status"] = "done"

    threading.Thread(target=work, daemon=True).start()
    return {"status": "running", "job": jid, "stage": job["stage"]}


def dossier_rebuild_status(job_id):
    """The stage of a dossier rebuild while it runs, then its result (or an error if the job is unknown)."""
    job = lena_state.dossier_jobs.get(job_id)
    if job is None:
        return {"status": "error", "reason": "That dossier rebuild is no longer known (was Lena restarted?)."}
    if job["status"] == "running":
        return {"status": "running", "job": job_id, "stage": job["stage"]}
    return job["result"]
