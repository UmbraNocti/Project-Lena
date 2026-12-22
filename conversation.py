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
conversation.py: the conversational pipeline and what goes with it.

Moved out of controller.py unchanged: run_conversational_pipeline() (temporal anchor, recall, the reply gate,
the model call, seeding, the image gate), the short-term memory of the last direct-chat exchange, the post-reply
image gate, bulk ingestion of a long paste, and the LOG.txt record of each exchange. Direct chat, bulk ingestion,
external bridges and the game bridge all come through run_conversational_pipeline(); that is the point of it.
The short-term memory and the image jobs live in lena_state.
"""

import importlib.util
import re
import threading
import time
import uuid
from datetime import datetime

import image_tags
import lena_state
import llm_client
from lena_config import (
    AMNESIA_MEMORY, BULK_EXTRACTION_CHAR_CAP, CHAT_MAX_TOKENS, DEFAULT_BULK_EXTRACTION_PROMPT, DEGRADED_MEMORY_NOTE,
    EMPTY_REPLY_MESSAGE, GAME_MEMORY_CLOSE, GAME_MEMORY_OPEN, IMAGES_DIR, LISTENING_ACK_MESSAGE, LISTENING_WARNING, LOG_FILE, NO_VISION_NOTE,
    NULL_RESPONSE_TOKEN, RECALL_CHARS, RECALL_GATE_CHARS, ROOT, VISION_FAILED_NOTE, load_prompt_file,
    load_system_prompt, logs_enabled,
)
from memory_gateway import get_memories, note_llm_outage, resolve_temporal_anchor, run_seed, run_seed_sync


# ── Deferred image gate ──────────────────────────────────────────────────────
# The reply is sent first; the image decision runs afterwards in a background
# thread and the UI polls /image/result/<token> for the outcome.
IMAGE_JOB_TTL_SECONDS = 300

# Without a vision route the model never saw the image, so only a fairly
# strong match is worth putting in front of the gate (the pre-vision floor).
BLIND_IMAGE_SHOW_FLOOR = 0.10


def get_short_term():
    """Returns the last direct-chat (user, ai) exchange, or ("", "")."""
    with lena_state.short_term_lock:
        return lena_state.short_term


def set_short_term(user_msg, ai_msg):
    with lena_state.short_term_lock:
        lena_state.short_term = (user_msg, ai_msg)


def clear_short_term():
    set_short_term("", "")


def build_image_note(allowed, candidates_by_path):
    """System-prompt note describing the attached images to the model."""
    lines = []
    any_recalled = False
    for i, entry in enumerate(allowed, 1):
        if entry["recalled"]:
            any_recalled = True
            cand = candidates_by_path.get(entry["path"], {})
            date = datetime.fromtimestamp(cand["origin_time"]).strftime("%Y-%m-%d") if cand.get("origin_time") else "unknown date"
            desc = f" Stored description: {cand['description']}" if cand.get("description") else ""
            lines.append(f"Image {i}: recalled from memory (saved {date}).{desc}")
        else:
            lines.append(f"Image {i}: just uploaded by the user this turn. They are showing it to you: "
                         "acknowledge it and relate what it shows to their message.")
    note = "Attached images, in order:\n" + "\n".join(lines)
    if any_recalled:
        note += ("\nRecalled images are memories, not something the user just sent, and the user "
                 "cannot see them unless a separate step shows one after your reply — never say "
                 "\"as you can see\" about them. Use them to reason and stay consistent; mention "
                 "them only when relevant.")
    note += "\nIf no image is actually visible to you, ignore this note."
    return note


def gate_image(candidate, top_two_texts, user_message, ai_response=None, model_saw_image=False):
    """Call image_gate.py to decide whether a retrieved image is worth showing."""
    gate_path = ROOT / "image_gate.py"
    if not gate_path.exists():
        print("[WARNING] image_gate.py missing — images will not be shown.")
        return False
    try:
        spec = importlib.util.spec_from_file_location("image_gate", gate_path)
        gate_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate_mod)
        return gate_mod.should_show_image(
            candidate["percentile"] * 100,
            candidate["origin_time"],
            top_two_texts,
            user_message,
            ai_response=ai_response,
            description=candidate.get("description"),
            model_saw_image=model_saw_image,
        )
    except Exception as e:
        print(f"[WARNING] image_gate.py error: {e}")
        return False


def gate_reply(comment_text, memories, speaker):
    """Call reply_gate.py to decide whether a comment is worth replying to."""
    gate_path = ROOT / "reply_gate.py"
    if not gate_path.exists():
        print("[WARNING] reply_gate.py missing — defaulting to silence.")
        return False
    try:
        spec = importlib.util.spec_from_file_location("reply_gate", gate_path)
        gate_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate_mod)
        return bool(gate_mod.should_reply(comment_text, memories, speaker))
    except Exception as e:
        print(f"[BRIDGE] reply_gate.py error, defaulting to silence: {e}")
        return False


def start_image_job(job):
    """Starts the post-reply image gate for a job dict from
    run_conversational_pipeline and returns the token the UI polls with."""
    token = uuid.uuid4().hex
    now = time.time()
    with lena_state.IMAGE_JOBS_LOCK:
        for t in [t for t, j in lena_state.IMAGE_JOBS.items() if now - j["created"] > IMAGE_JOB_TTL_SECONDS]:
            del lena_state.IMAGE_JOBS[t]
        lena_state.IMAGE_JOBS[token] = {"status": "pending", "image": None, "created": now}

    def _run():
        show = gate_image(job["candidate"], job["top_two_texts"], job["user_message"],
                          ai_response=job["ai_response"], model_saw_image=job["saw"])
        with lena_state.IMAGE_JOBS_LOCK:
            lena_state.IMAGE_JOBS[token].update(
                status="done",
                image=f"/images/{job['candidate']['filename']}" if show else None,
            )

    threading.Thread(target=_run, daemon=True).start()
    return token


# ── Shared stages ────────────────────────────────────────────────────────────
# The pieces every generating path is built from: the chat pipeline below, and its close-bridge variant
# (close_bridge.py). A variant changes what goes into them (which recall, which persona, which labels), not how
# a prompt is put together or how the model is called.

def compose_system(base, *sections):
    """A system prompt: the base, then each non-empty section, separated by a blank line."""
    content = base
    for section in sections:
        if section:
            content += f"\n\n{section}"
    return content


def labeled(open_label, text, close_label=GAME_MEMORY_CLOSE):
    """`text` between a section's labels ([MEMORY: ...] ... [/MEMORY]), or "" when there is no text."""
    return f"{open_label}\n{text}\n{close_label}" if text else ""


def compose_messages(system_content, final_user, history=()):
    """The message list: the system prompt, earlier (said, answered) pairs, then the message being answered."""
    messages = [{"role": "system", "content": system_content}]
    for said, answered in history or ():
        messages.append({"role": "user", "content": said})
        messages.append({"role": "assistant", "content": answered})
    messages.append({"role": "user", "content": final_user})
    return messages


def generate(messages, max_tokens, temperature, images=None, preferred_tier=None, vision_failure_note=None):
    """The model call. Returns (text, images_sent, error): error is the exception when the model could not be
    reached, else None; text is "" then, or when the model said nothing."""
    kwargs = {}
    if preferred_tier:
        kwargs["preferred_tier"] = preferred_tier
    try:
        text, meta = llm_client.get_completion(
            messages=messages, max_tokens=max_tokens, temperature=temperature, timeout=180,
            images=images or None, return_meta=True, vision_failure_note=vision_failure_note, **kwargs,
        )
        return text or "", meta["images_sent"], None
    except Exception as e:
        return "", 0, e


def run_conversational_pipeline(user_message, speaker, canon=None, image_filename=None,
                                 include_short_term_context=True, extra_note=None, source="ui", gate=None,
                                 label_memory=False):
    """
    THE single deterministic conversational pipeline:
        TEMPORAL ANCHOR -> RECALL -> RESPONSE-WORTHINESS GATE ->
        LLM (with images, if a vision route exists) ->
        POST RESPONSE -> SEED -> (after the reply) IMAGE GATE

    Used by: direct chat, bulk-ingestion's extracted query, and bridge full-mode.
    `source` is "ui" for anything typed in Lena's own chat box (direct chat and bulk
    ingestion) and "bridge" for comments arriving through a bridge. The reply gate
    only runs for bridges: someone talking to Lena directly always gets an answer,
    with no LLM call spent deciding that.
    `include_short_term_context` controls whether the prior direct-chat
    exchange (see get_short_term) is threaded in and then replaced by this
    one — true for direct chat (including its bulk-ingestion offshoot),
    false for bridge comments, which are stateless and never inherit the
    user's last chat turn.

    `gate` lets a caller that owns the conversation set the reply gate itself: None = the default for
    `source` (judged for "bridge", always open otherwise), "open" = always reply, "closed" = remember only,
    no reply and no recall or model call (a game passing state, not speaking). It forces the gate; it does
    not replace it.

    `label_memory` wraps the recalled memories in the close bridges' [MEMORY] labels, so a game's live note
    (`extra_note`, NOW) and what is recalled (the past) stay apart in the prompt (BridgeServices.ask).

    The gate is a pure "does this warrant a response" check — it must never
    be used as a confidence/knowledge gate. Recall makes no LLM call, so the
    gate simply reads the start of the recalled memories; a decline skips the
    reply call entirely. The exchange
    is still seeded either way, since every exchange gets recorded
    automatically — a gate decline only means no reply was generated.

    Returns (ai_response_or_None, image_job_or_None, gated_out: bool). image_job
    is a dict for start_image_job() — the post-reply show/don't-show decision
    for a recalled image — or None when no image was a candidate.
    """
    if gate == "closed":
        run_seed(user_message, NULL_RESPONSE_TOKEN, speaker, image_filename, canon)
        print(f"[GATE] Forced shut — seeded, no reply generated for {speaker}.")
        return None, None, True
    labeled_message = f"{speaker} said: {user_message}"
    prev_user, prev_ai = get_short_term() if include_short_term_context else ("", "")

    # A WAITING IMAGE — last turn Lena asked what an uploaded image was (image_tags.followup_line()). This message is
    # the answer; the image is tagged from it after the reply (see SEED), so it never overlaps this turn's recall.
    # Only a person typing can be asked: the chat box, or the player in the game's chat (a bridge's own automated
    # calls carry no short-term context, so they never consume or set a waiting image).
    can_ask = source == "ui" or (source == "game" and include_short_term_context)
    waiting_image = None
    if can_ask and lena_state.pending_image_tags and not image_filename:
        waiting, waiting_canon = lena_state.pending_image_tags
        waiting_image = waiting if waiting_canon == canon else None

    # TEMPORAL ANCHOR — a deterministic cue check on the message (and, for unmistakable references, the
    # user's previous message); the LLM resolves a date only when a cue is present. Otherwise: now.
    prev_said = re.sub(r"^.{0,60}? said: ", "", prev_user or "", count=1)
    anchor_time = resolve_temporal_anchor(user_message, previous=prev_said)

    # RECALL — one deterministic pass: identity, vector hits, handles; recency measured from the anchor
    vision = llm_client.vision_mode()
    recall_problems = []
    final_memories, image_candidates = get_memories(
        user_message, max_chars=RECALL_CHARS, anchor_time=anchor_time,
        include_images=True, canon=canon,
        max_images=llm_client.vision_max_images() if vision else 1,
        speaker=speaker, problems_out=recall_problems,
    )

    # RESPONSE-WORTHINESS GATE — bridges only (a direct chat message is always answered); reads the
    # same memories, trimmed
    if gate != "open" and source == "bridge" and not gate_reply(user_message, final_memories[:RECALL_GATE_CHARS], speaker):
        run_seed(user_message, NULL_RESPONSE_TOKEN, speaker, image_filename, canon)
        print(f"[GATE] Declined — seeded, no reply generated for {speaker}.")
        return None, None, True

    image_candidates = [c for c in image_candidates if (IMAGES_DIR / c["filename"]).is_file()]
    top_two_texts = [
        line for line in final_memories.split("\n")
        if line.strip() and not line.startswith("[")
    ][:2]

    # Images the model will reason over: this turn's upload first, then
    # recalled ones. filter_images applies the cap and the privacy switch.
    vision_images = []
    candidates_by_path = {}
    if vision:
        if image_filename:
            vision_images.append({"path": IMAGES_DIR / image_filename, "recalled": False})
        for c in image_candidates:
            path = IMAGES_DIR / c["filename"]
            candidates_by_path[path] = c
            vision_images.append({"path": path, "recalled": True})
        vision_images = llm_client.filter_images(vision_images)

    # Build system prompt
    system_prompt = load_system_prompt()
    now = datetime.now().strftime("%A, %B %d, %Y - %I:%M %p")
    memories = final_memories if final_memories and final_memories != AMNESIA_MEMORY else ""
    if label_memory:
        memories = labeled(GAME_MEMORY_OPEN, memories)
    system_content = compose_system(
        f"{system_prompt if system_prompt else 'You are a helpful AI assistant.'}\n\nCurrent date and time: {now}",
        extra_note,
        memories,
        DEGRADED_MEMORY_NOTE.format(problems="; ".join(recall_problems)) if recall_problems else "",
        build_image_note(vision_images, candidates_by_path) if vision_images else "",
        NO_VISION_NOTE if image_filename and not vision else "",
    )

    # LLM reasoning
    prev_user, prev_ai = get_short_term() if include_short_term_context else ("", "")
    messages = compose_messages(system_content, labeled_message,
                                [(prev_user, prev_ai)] if prev_user and prev_ai else ())
    ai_response, images_sent, llm_error = generate(
        messages, CHAT_MAX_TOKENS, 0.7, images=vision_images,
        vision_failure_note=VISION_FAILED_NOTE if image_filename else None,
    )

    # NO REPLY — the model could not be reached or said nothing. The message is still remembered (with no
    # reply), the outage is remembered once, and the user gets a plain explanation from the code itself.
    # A bridge posts nothing.
    if llm_error is not None or not ai_response.strip():
        message = llm_client.describe_failure(llm_error) if llm_error is not None else EMPTY_REPLY_MESSAGE
        print(f"[CHAT][WARNING] No reply generated: {llm_error if llm_error is not None else 'the model returned nothing'}")
        run_seed(user_message, NULL_RESPONSE_TOKEN, speaker, image_filename, canon)
        if llm_error is not None:
            note_llm_outage(llm_error)
        append_log(labeled_message, message)
        if source in ("bridge", "game"):
            return None, None, True
        return message, None, False
    lena_state.llm_outage_noted = False

    # IMAGE TAGS — what this turn's upload is, from what was said about it (image_tags.py): the user's message, then
    # Lena's reply if a vision model saw the image, then (still short) its description read against the conversation.
    # Runs before the reply goes back, so that when none of them says what the image is, Lena's question about it can
    # go out with the reply (a deterministic line, not the model's). The description costs a vision call here only
    # when the first two fall short, and seed stores that same description rather than making its own.
    upload_tags, shown_reply = None, ai_response
    if image_filename:
        saw_upload = images_sent > 0 and any(not e.get("recalled") for e in vision_images)
        # The user's own message only: an earlier exchange is about an earlier image, and would tag this one with it.
        upload_tags, needs_context = image_tags.tag_image(labeled_message, ai_response, saw_image=saw_upload,
                                                          image_filename=image_filename)
        if needs_context and can_ask:
            lena_state.pending_image_tags = (image_filename, canon)
            shown_reply = f"{ai_response}\n\n{image_tags.followup_line(saw_upload)}"

    # POST RESPONSE
    if include_short_term_context:
        set_short_term(labeled_message, ai_response)
    append_log(labeled_message, shown_reply)

    # SEED
    run_seed(user_message, ai_response, speaker, image_filename, canon, image_tags=upload_tags)
    if waiting_image:
        lena_state.pending_image_tags = None      # cleared only now: a turn that failed above leaves it waiting
        def _tag_waiting(fn=waiting_image, text=labeled_message):
            from dream_control import activity
            with activity():                      # the same contract as every background memory write
                image_tags.link_tags(fn, image_tags.tag_from_text(text))
        threading.Thread(target=_tag_waiting, daemon=True).start()

    # IMAGE CANDIDATE — the best recalled image goes to the post-reply gate.
    # If the model actually saw it, any recalled match qualifies (the gate
    # decides); if it worked blind, only a strong match is worth asking about.
    image_job = None
    if image_candidates:
        best = image_candidates[0]
        saw = images_sent > 0 and (IMAGES_DIR / best["filename"]) in {e["path"] for e in vision_images}
        if saw or best["percentile"] >= BLIND_IMAGE_SHOW_FLOOR:
            image_job = {
                "candidate": best, "top_two_texts": top_two_texts,
                "user_message": user_message, "ai_response": ai_response, "saw": saw,
            }

    return shown_reply, image_job, False


def extract_bulk_query(user_message):
    """
    Small, deterministic LLM call: does this bulk dump contain a question,
    request, decision, or actionable statement Lena should respond to?
    Returns None if not (or on failure — fails closed to silence, not error),
    else the extracted query string.
    """
    prompt = load_prompt_file("bulk_extraction_prompt.txt") or DEFAULT_BULK_EXTRACTION_PROMPT
    excerpt = user_message[:BULK_EXTRACTION_CHAR_CAP]
    try:
        result = llm_client.get_completion(
            system_prompt=prompt,
            user_text=excerpt,
            max_tokens=300,
            temperature=0.1,
            timeout=60,
            preferred_tier="small",
        ).strip()
    except Exception as e:
        print(f"[LISTEN] Bulk extraction failed: {e}")
        raise
    if not result or result.strip().upper() == "NO":
        return None
    return result


def handle_bulk_ingestion(user_message, speaker, image_filename, canon=None):
    """
    Long-form / bulk-ingestion flow:
        SEED ALL -> BULK QUESTION EXTRACTION -> NO: ack, DONE
                                              -> query: re-enter the normal
                                                 conversational pipeline

    The whole payload is seeded durably regardless of size — no recall or
    context-window fitting is attempted against the raw dump itself. Only a
    small extraction call ever sees an excerpt of it. If something in there
    warrants a reply, the extracted query becomes a normal conversational
    input and runs through the exact same pipeline as direct chat (anchor,
    recall, gate, LLM, seed) — it is not a special
    "bulk response" path.

    Returns (ai_response, image_job_or_None) — see run_conversational_pipeline.
    """
    # Step 1 — seed the entire raw block immediately (AI side NULL)
    run_seed_sync(user_message, NULL_RESPONSE_TOKEN, speaker, image_filename, canon)
    print(f"[LISTEN] Seeded raw block ({len(user_message)} chars)")

    # Step 2 — bulk question extraction
    try:
        extracted_query = extract_bulk_query(user_message)
    except Exception as e:
        return (f"{LISTENING_ACK_MESSAGE} But I couldn't check it for a question: "
                f"{llm_client.describe_failure(e).removeprefix('[Lena] ')}"), None

    # Step 3 — nothing actionable found
    if extracted_query is None:
        print("[LISTEN] Nothing actionable found in bulk import.")
        return LISTENING_ACK_MESSAGE, None

    # Step 4 — re-enter the normal conversational pipeline with the extracted query
    print(f"[LISTEN] Extracted query: {extracted_query[:80]}")
    ai_response, image_job, gated_out = run_conversational_pipeline(
        extracted_query, speaker, canon=canon, image_filename=None,
        include_short_term_context=True,
        extra_note=LISTENING_WARNING,
    )
    if gated_out:
        return LISTENING_ACK_MESSAGE, None
    return ai_response, image_job


def append_log(user_msg, ai_msg):
    """Appends one exchange to LOG.txt, unless the log_files setting is false."""
    if not logs_enabled():
        return
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"----------\n")
        f.write(f"[{timestamp}]\n")
        f.write(f"{user_msg}\n")
        f.write(f"AI: {ai_msg}\n\n")
