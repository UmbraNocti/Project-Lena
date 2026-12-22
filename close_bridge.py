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
close_bridge.py: the close bridge, Lena's side of BridgeServices (bridge_host.py) for a game bridge.

The close bridge is a variant of the conversational pipeline, the way Director Mode is: the same stages, built
from the same pieces (conversation.compose_system / compose_messages / generate, memory_gateway's seeds), with a
few settings changed:

  recall     Director's (director_session.director_recall): the canon's story, with the dossier of the character
             being played. No temporal anchor: story time is not wall-clock time.
  persona    the bridge's own prompt in place of system.txt (a colonist, the chronicler, an overheard talk).
  NOW/MEMORY the game's note is NOW; recall and the story so far are labelled MEMORY.
  seeding    at commit, under whoever the bridge says spoke (a character, the story itself), never as Lena's reply.
  history    the bridge's own (said, answered) pairs; Lena's short-term memory is never used.

BridgeServices.ask() is the plain pipeline itself (conversation.run_conversational_pipeline, with label_memory).
What to write, who writes it and what it is about are the bridge's decisions (BRIDGES.md); this only renders.
"""

import director_helpers
import llm_client
from conversation import append_log, compose_messages, compose_system, generate, labeled
from director_session import director_recall, director_vision
from lena_config import (
    GAME_MEMORY_OPEN, GAME_STORY_OPEN, IMAGES_DIR, JOURNAL_MAX_TOKENS, NULL_RESPONSE_TOKEN, SETTINGS, load_prompt_file,
    load_system_prompt,
)
from memory_gateway import run_seed, run_spoken_exchange_seed


def close_turn(canon, system_prompt, final_user, recall_text=None, playing=None, note=None, history=None,
               image_filename=None, tail=True, max_tokens=JOURNAL_MAX_TOKENS, temperature=0.7):
    """
    One generation of the close bridge; nothing is remembered (the commit functions below do that).

    recall_text: what recall is about (None: no recall and no story text, only the prompt and the note).
    playing: the character being played, recalled with their gist and dossier. tail=False leaves out the latest
    story text (recall stays). image_filename: an image the speaker just attached.
    Returns (text, dossier_records, error); error is the exception when the model could not be reached.
    """
    if recall_text is not None:
        memories, dossiers, _warning, image_candidates = director_recall(recall_text, canon, speaking_as=playing)
    else:
        memories, dossiers, image_candidates = "", [], []
    vision_images, image_note = director_vision(image_candidates)
    if image_filename and llm_client.vision_mode():
        vision_images = llm_client.filter_images(
            [{"path": IMAGES_DIR / image_filename, "recalled": False}] + list(vision_images))
    raw_tail = (director_helpers.get_story_tail_chars(canon, chars=int(SETTINGS["director_tail_chars"]))
                if recall_text is not None and tail else "")
    system_content = compose_system(
        system_prompt,
        labeled(GAME_MEMORY_OPEN, memories),
        labeled(GAME_STORY_OPEN, raw_tail),
        image_note,
        note,
    )
    messages = compose_messages(system_content, final_user, history)
    text, _images_sent, error = generate(messages, int(max_tokens), temperature, images=vision_images,
                                         preferred_tier="large")
    return text, dossiers, error


def draft_journal(canon, recall_text, note, tail=True, max_tokens=None):
    """
    One journal entry, written the way Director Mode writes a block: recall on the canon (with the dossiers of
    everyone named), the latest story text, then one generation. `note` (the game's own events, colony state and
    reference entries) goes only into this call's system prompt: raw game events never enter Lena's memory, only
    the entry does, once commit_journal() accepts it.
    Returns (text, dossier_records); text is "" when the model could not be reached or said nothing.
    """
    system_prompt = load_prompt_file("rimworld_journal_prompt.txt") or load_system_prompt()
    text, dossiers, error = close_turn(canon, system_prompt, "Write the next journal entry.", recall_text=recall_text,
                                       note=note, tail=tail, max_tokens=max_tokens or JOURNAL_MAX_TOKENS)
    if error is not None:
        print(f"[JOURNAL][WARNING] No entry generated: {llm_client.describe_failure(error, saved=False)}")
    return text, dossiers


def commit_journal(canon, text, dossiers):
    """Accepts a journal entry: appended to the story file and seeded as story text (no speaker), like a Director
    commit but without the dossier pass. Game bridges keep no dossiers: the game holds the state, and the dream's
    person gists (persona.py) are where people are summed up. A dossier pass here credited the narrator's knowledge
    to everyone the entry named. `dossiers` is accepted and ignored."""
    director_helpers.commit_story_block(canon, text)
    run_seed(text, NULL_RESPONSE_TOKEN, None, None, canon)


def open_reply(canon, speaker, text, system_prompt, note=None, history=None, image_filename=None,
               playing=None, recall=True, tail=True):
    """
    `speaker` says `text` in the canon's story and Lena answers under the bridge's own `system_prompt`, with
    nothing remembered. `playing` (default the speaker) is the character recalled with their gist and dossier.
    recall=False: no memory and no story text at all, only the prompt and the note (a colonist's backstory is
    written from the game's packet alone). history: the last few (said, answered) pairs of this conversation.
    Returns (answer, dossier_records); answer is "" when the model could not answer. Pass the result to
    commit_exchange() to remember the exchange.
    """
    who = playing or speaker
    answer, dossiers, error = close_turn(canon, system_prompt, f"{speaker} said: {text}",
                                         recall_text=f"{who}\n{text}" if recall else None, playing=who,
                                         note=note, history=history, image_filename=image_filename, tail=tail,
                                         temperature=0.8)
    if error is not None:
        print(f"[GAME][WARNING] No answer to {speaker}: {llm_client.describe_failure(error, saved=True)}")
    return answer.strip(), dossiers


def commit_exchange(canon, speaker, text, answer, answered_by, dossiers=None, image_filename=None):
    """
    Remembers an exchange: the speaker's line under the speaker, the answer under `answered_by` (a character's own
    name, never Lena's), or as plain story text with no speaker when answered_by is None (the world answered), or
    nothing more when the answer is empty. Only seeded (no dossier pass; see BRIDGES.md).
    """
    label = f"{speaker} said: {text}"
    if not answer:
        append_log(label, "(no answer)")
    else:
        append_log(label, f"[as {answered_by}] {answer}" if answered_by else f"[narration] {answer}")
    run_spoken_exchange_seed(text, speaker, answer or NULL_RESPONSE_TOKEN, answered_by, image_filename, canon,
                             dossiers or [])


def character_reply(canon, speaker, text, character, system_prompt, note=None, history=None, image_filename=None):
    """
    One in-character answer: `speaker` says `text` to `character`, a person in the canon's story, and Lena answers
    as that person; open_reply() with the character as the one played, then commit_exchange() with the answer under
    the character's own name. Returns the answer, or None when the model could not answer (the line is still
    remembered).
    """
    answer, dossiers = open_reply(canon, speaker, text, system_prompt, note=note, history=history,
                                  image_filename=image_filename, playing=character)
    if not answer:
        commit_exchange(canon, speaker, text, "", character, [], image_filename)
        return None
    commit_exchange(canon, speaker, text, answer, character, dossiers, image_filename)
    return answer
