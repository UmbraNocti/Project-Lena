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
bridge_host.py: starting, running and stopping bridges.

Moved out of controller.py. Two contracts, both ending in the one pipeline (conversation.run_conversational_pipeline):

  External bridges (Reddit, Discord, email, RSS, a dropped file): run(mode, canon, process_comment, stop_event).
  A bridge only supplies input; process_bridge_comment() applies the canon, the reply gate and the pipeline.

  Internal bridges (rimworld_bridge.py): the same run(), plus a services argument, BridgeServices, that talks to
  Lena the way her own chat box does, in a canon of the bridge's choosing, with the reply gate forced open or shut.

Which bridge is running, its mode and canon, its module, thread and stop event are in lena_state.
"""

import importlib.util
import inspect
import threading

import lena_state
from conversation import clear_short_term, run_conversational_pipeline
import close_bridge
from dream_control import activity, request_stop_dream_and_wait, reset_idle_timer
from lena_config import BRIDGES, NULL_RESPONSE_TOKEN, ROOT, coprocessing_enabled
from memory_gateway import move_canon_after, rename_canon, run_seed
import director_helpers


def _load_bridge_module(platform):
    script = BRIDGES.get(platform)
    if not script:
        return None
    path = ROOT / script
    if not path.exists():
        print(f"[BRIDGE] Configured script not found: {path}")
        return None
    try:
        spec = importlib.util.spec_from_file_location(f"bridge_{platform}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not hasattr(mod, "run"):
            print(f"[BRIDGE] {script} has no run() function — cannot start.")
            return None
        return mod
    except Exception as e:
        print(f"[BRIDGE] Failed to load {script}: {e}")
        return None


def _bridge_call(person=False):
    """dream_control.activity labelled with the active bridge: the concurrency contract (BRIDGES.md)."""
    return activity(person=person, label=f"BRIDGE:{lena_state.bridge_active}")


def process_bridge_comment(comment_text, speaker):
    """
    Process a comment from an active bridge. This is the same conversational
    pipeline as direct chat — bridge input just enters through a different
    source. Two bridge-specific sub-modes on top of that:
      - "listen": deliberately never generates a reply, only records. This is
        a bridge configuration choice, separate from the response-worthiness
        gate (which still runs for "full" mode below).
      - "full": runs the standard pipeline. Short-term context is NOT
        threaded in — a bridge conversation is a distinct per-speaker
        thread, not a continuation of the user's own direct chat turn, and
        past exchanges come back through recall.
    """
    with _bridge_call(person=False):         # another person writing to Lena, not the user at her side
        canon = lena_state.bridge_canon

        if lena_state.bridge_mode == "listen":
            # a dropped file is a document, not someone talking: its name is the speaker (Speakers table), and
            # its text is stored as it is, with no "<name> said:" label
            run_seed(comment_text, NULL_RESPONSE_TOKEN, speaker, None, canon, document=(lena_state.bridge_active == "file"))
            print(f"[BRIDGE:{lena_state.bridge_active}] Listen mode — seeded, no reply considered.")
            return None

        ai_response, _image_job, gated_out = run_conversational_pipeline(
            comment_text, speaker, canon=canon, image_filename=None,
            include_short_term_context=False, source="bridge",
        )
        if gated_out:
            print(f"[BRIDGE:{lena_state.bridge_active}] Gate declined — seeded, no reply.")
            return None

        print(f"[BRIDGE:{lena_state.bridge_active}] Replying to {speaker}.")
        return ai_response


class BridgeServices:
    """
    The 'internal' bridge contract. A bridge that is a front-end for Lena's own chat (rimworld_bridge.py) gets
    this in addition to process_comment. Like the external contract it goes through the reply gate, but the
    bridge forces it open (talking to her, writing a journal) or shut (passing game state).

    It is the one thing a bridge cannot import: the pipeline and its idle/dream handling live in the running
    controller process. Every method that reaches the model or memory runs inside _bridge_call, so the
    single-thread / concurrent rule (holding while Lena dreams) is enforced here, not by the bridge. Everything else a bridge needs (canon names, story files, the images folder) it imports
    from director_helpers / image_describe directly.
    """

    @staticmethod
    def ask(text, speaker, canon, image_filename=None, user_initiated=True, reply=True, note=None):
        """
        One message through the normal conversational pipeline, scoped to `canon`, spoken as `speaker`.
        Returns the reply text, or None when the model could not answer (the message is still remembered).
        user_initiated=True is a person typing: it resets the idle timer, stops a running dream like the UI does,
        and keeps one exchange of short-term context. Automatic requests pass False so they never disturb either.
        reply=False forces the reply gate shut: the text is only remembered (game state, new-colonist entries)
        and None comes back without any model call; reply=True forces it open.
        note goes into this call's system prompt only (live game context): it is not remembered and not seeded.
        The recalled memories are labelled [MEMORY] so the note (NOW) and the past stay apart, as in every close-bridge
        prompt (close_bridge.py).
        """
        with _bridge_call(person=user_initiated):
            reply, _image_job, no_reply = run_conversational_pipeline(
                text, speaker, canon=canon, image_filename=image_filename,
                include_short_term_context=user_initiated, source="game",
                gate="open" if reply else "closed", extra_note=note, label_memory=True,
            )
        return None if no_reply else reply

    @staticmethod
    def character_reply(canon, speaker, text, character, system_prompt, note=None, history=None, image_filename=None,
                        person=True):
        """
        `speaker` says `text` to `character`, someone in the canon's story; Lena answers as that character, under
        the bridge's own `system_prompt`. The answer is remembered as the character's words, not Lena's. Returns
        the answer, or None when the model could not answer. See close_bridge.character_reply.
        person=False for work nobody is waiting on (it then waits out a dream instead of waking Lena).
        """
        with _bridge_call(person=person):
            return close_bridge.character_reply(canon, speaker, text, character, system_prompt, note=note, history=history,
                                        image_filename=image_filename)

    @staticmethod
    def open_reply(canon, speaker, text, system_prompt, note=None, history=None, image_filename=None, playing=None,
                   person=True, recall=True, tail=True):
        """
        One generation, nothing remembered: `speaker` says `text`, Lena answers under the bridge's `system_prompt`
        (the bridge decides afterwards who the answer belongs to). Returns (answer, handle); pass both to
        commit_exchange(). See close_bridge.open_reply. person=False for automated work (an overheard
        conversation): nobody is waiting, so it waits out a dream instead of waking Lena.
        """
        with _bridge_call(person=person):
            return close_bridge.open_reply(canon, speaker, text, system_prompt, note=note, history=history,
                                   image_filename=image_filename, playing=playing, recall=recall, tail=tail)

    @staticmethod
    def commit_exchange(canon, speaker, text, answer, answered_by, handle=None, image_filename=None):
        """
        Remembers an exchange from open_reply(): the speaker's line under the speaker; the answer under
        `answered_by` (a character), as plain story text when answered_by is None, or not at all when it is empty.
        Only seeded: no dossier pass. See close_bridge.commit_exchange.
        """
        with _bridge_call():
            close_bridge.commit_exchange(canon, speaker, text, answer, answered_by, handle, image_filename)

    @staticmethod
    def move_canon_after(canon, since, to_canon):
        """What was remembered in `canon` from real time `since` on moves to `to_canon`; nothing is deleted. See
        memory_gateway.move_canon_after."""
        with _bridge_call():
            return move_canon_after(canon, since, to_canon)

    @staticmethod
    def rename_canon(old, new):
        """Renames a canon and its story file; returns the name used. See memory_gateway.rename_canon."""
        with _bridge_call():
            return rename_canon(old, new)

    @staticmethod
    def rebuild_dossier(name, canon):
        """Forms or rebuilds one character's dossier and gist from what is remembered in `canon`, and waits for it
        (the body of the Director's dossier button, director_helpers.create_or_update_dossier_on_demand)."""
        try:
            with _bridge_call():
                return director_helpers.create_or_update_dossier_on_demand(name, canon)
        except Exception as e:
            print(f"[DOSSIER] Rebuild for {name!r} failed: {e}")
            return {"status": "error", "reason": str(e)}

    @staticmethod
    def journal_draft(canon, recall_text, note, tail=True, max_tokens=None):
        """Writes one journal entry, Director-style, without remembering anything. Returns (text, handle); text is
        "" when nothing came back. Pass both to journal_commit() to accept the entry. tail=False: no latest story
        text (recall stays); max_tokens: room for a longer entry than JOURNAL_MAX_TOKENS."""
        with _bridge_call():
            return close_bridge.draft_journal(canon, recall_text, note, tail=tail, max_tokens=max_tokens)

    @staticmethod
    def journal_commit(canon, text, handle):
        """Appends an accepted journal entry to the canon's story file and seeds it as story text (no dossier pass:
        game bridges keep no dossiers; see BRIDGES.md)."""
        with _bridge_call():
            close_bridge.commit_journal(canon, text, handle)

    @staticmethod
    def remember(canon, text):
        """Seeds `text` as story text (no speaker) in `canon`, and nothing else: no story file, no reply. For what
        the storyteller writes only for herself, like a colonist's backstory."""
        with _bridge_call():
            run_seed(text, NULL_RESPONSE_TOKEN, None, None, canon)

    @staticmethod
    def person_waiting():
        """
        Optional. A bridge whose worker may be held (BRIDGES.md) calls this the moment a person's message arrives,
        before it is queued: it resets the idle timer and, in single-thread mode, stops a running dream in the
        background, as a chat would. Without it the person simply waits until the dream finishes.
        """
        reset_idle_timer()
        if lena_state.dream_running and not coprocessing_enabled():
            threading.Thread(target=request_stop_dream_and_wait, daemon=True).start()


def start_bridge(platform, mode, canon):
    """Loads and launches a bridge script in a background thread."""

    if lena_state.bridge_active:
        return (f"[Bridge] {lena_state.bridge_active} is already active ({lena_state.bridge_mode} mode). "
                f"Type !quit first.")

    mod = _load_bridge_module(platform)
    if mod is None:
        if platform not in BRIDGES:
            return (f"[Bridge] No bridge configured for '{platform}'. "
                    f"Add 'bridge_{platform} = <script>.py' to settings.txt.")
        return f"[Bridge] Failed to load bridge for '{platform}' — check console."

    # A state change: the last exchange belongs to what came before (the chat box, another canon), so it is
    # dropped rather than handed to the bridge's first turn. Same on stop_bridge().
    clear_short_term()
    lena_state.bridge_active     = platform
    lena_state.bridge_mode       = mode
    lena_state.bridge_canon      = canon
    lena_state.bridge_module     = mod
    lena_state.bridge_stop_event = threading.Event()

    # A bridge whose run() declares a `services` parameter also gets BridgeServices (the per-message
    # canon and speaker, image attachment, story-file appends). Older bridges keep the original contract.
    run_kwargs = {}
    try:
        if "services" in inspect.signature(mod.run).parameters:
            run_kwargs["services"] = BridgeServices()
    except (TypeError, ValueError):
        pass
    lena_state.bridge_thread = threading.Thread(
        target=mod.run,
        args=(mode, canon, process_bridge_comment, lena_state.bridge_stop_event),
        kwargs=run_kwargs,
        daemon=True,
    )
    lena_state.bridge_thread.start()

    canon_note = f"canon '{canon}'" if canon else "no canon (blank/general)"
    print(f"[BRIDGE] Started {platform} in {mode} mode, {canon_note}.")
    return (f"[Bridge] {platform} started in {mode} mode, {canon_note}. "
            f"Normal chat is locked until !quit.")


def stop_bridge():
    """Signals the active bridge to stop and clears bridge state."""

    if not lena_state.bridge_active:
        return "[Bridge] No bridge is currently active."

    platform = lena_state.bridge_active
    if lena_state.bridge_stop_event:
        lena_state.bridge_stop_event.set()

    lena_state.bridge_active     = None
    lena_state.bridge_mode       = None
    lena_state.bridge_canon      = None
    lena_state.bridge_module     = None
    lena_state.bridge_stop_event = None
    lena_state.bridge_thread     = None
    clear_short_term()                       # the bridge's last exchange does not follow the user back into chat

    print(f"[BRIDGE] Stopped {platform}. Back to normal chat.")
    return f"[Bridge] {platform} stopped. Back to normal chat."
