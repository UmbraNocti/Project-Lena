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
rimworld_bridge.py: a bridge between a running RimWorld game (the "Lena Link" mod) and Lena.

Start it from Lena's chat box with  !rimworld  (or  !rimworld listen  for chat only, no automatic journals).
It listens on 127.0.0.1 only. The game mod talks to it; nothing else does.

What it does
  * CHAT, three ways, by who is speaking to whom (see PROMPTS below):
      - to nobody in particular: the player talks to Lena about the colony and its story. Her normal
        conversational pipeline, reply gate forced open; the message and her reply are remembered.
      - the player to a colonist (a colonist is selected, the player speaks as themself, "Anonymous"): a voice
        with no body speaks to that colonist, and Lena answers as the colonist.
      - a colonist to a colonist (the player has chosen someone to speak as): Lena answers as the one spoken to.
      - a colonist to no one (someone chosen to speak as, nobody selected): said aloud or thought. Lena decides
        what answers: another colonist within earshot, the world (a line of narration, remembered as story text
        with no speaker), the colonist's own second thought, or nothing.
    In the last two the answer is remembered as the colonist's own words, not Lena's, and the dossier pass runs
    over the exchange, so the conversations shape who that colonist is in later journals. The live game context
    the mod sends with a message (colony right now, reference entries for animals, xenotypes, factions and
    illnesses it mentions) goes into the system prompt of that one call only and is never remembered.
  * JOURNALS: the mod sends game events, colony snapshots and reference entries. The bridge keeps them, each with
    its game date, and at the end of a game day asks Lena for a first-person journal entry by the colonist best
    placed to tell it. A day with too little in it is carried into the next (so a quiet stretch becomes one entry
    looking back over several days); a day with too much is split into entries that overlap a little, the overlap
    marked as already told. What is waiting is kept in rimworld_bridge_state.json so a restart of Lena loses nothing. This is written the way Director
    Mode writes a block (recall on the canon, the latest story text, one generation); the events never enter
    memory. Only the finished entry does: appended to stories/<canon>.txt, seeded as story text, and the dossiers
    of the people it names are updated, as a Director commit does.
  * COLONISTS: the game always knows who a colonist is, so that is never remembered. Each journal, talk and chat
    carries live cards for the people in it ("people": the mod's own text, rendered by render_people into the
    context of that one call). Memory holds only what was said or written, plus one exception: once per colonist
    the mod asks for a backstory (assignment kind "backstory", with the game's packet). Lena writes it as the
    storyteller and it is remembered as story text headed "Backstory of <name>:", never shown and never in the
    journal. From then on that is where their background lives. Its proper names (hometowns, groups, ships,
    people) are made by the game's own name generators and sent with it ("names"), so the model is given names
    to use instead of lists of names to avoid.
  * VOICE AND MOOD: a journal assignment (the mod's ledger chooses writer and material) opens with the writer's
    mood and what feeds it ("mood_lens"), the lens for the rest, then how they write: Intellectual, Artistic and
    Social ("voice", raw levels) turned into instructions by voice_text (depth of thought, quality of language,
    clarity, length; swearing only for the roughest voices). Talks and chat give each full card's spoken voice the same way. No game call
    carries the latest story text: the game holds the continuity, and recall the longer past.
  * SCREENSHOTS: a chat message may carry a screenshot. It is saved to images/ and goes through the pipeline as
    an uploaded image, exactly as if it had been attached in the web UI. Journals never carry an image.

Canon
  Whatever canon the bridge was started with is ignored. Every message is scoped to the colony's name
  (normalized the way Director Mode normalizes a canon, so the story file and the memories match). A
  message that arrives before the colony has a name is held here and delivered under the colony's canon as
  soon as a named colony shows up. Events from before the name are held with their dates (and saved, so a
  restart keeps them); once there is a name they are told first, in order, a day at a time, as if Lena had
  been listening from the landing, and the naming itself is the last of them.

The contract with Lena (bridge_host.py) is  run(mode, canon, process_comment, stop_event, services=None).
`services` is bridge_host.BridgeServices: ask(), journal_draft() and journal_commit(). Canon names and the images
folder come from director_helpers / image_describe imports.

HTTP API (JSON, all on 127.0.0.1:<port>)
  GET  /status                      -> what the bridge is holding and doing
  POST /chat    {colony, cid?, speaker, to?, text, image_b64?, context?}  -> {id, queued}   (id = request id)
                cid = the mod's own id for the message; it comes back on the reply, which is how the mod matches them
                speaker = who the player speaks as ("Anonymous" = themself); to = the colonist spoken to, "" for
                Lena. A mod that sends no `to` at all is the first version, whose `speaker` was the selected
                pawn: that pawn is taken as the one spoken to and the player as Anonymous.
                context = {snapshot: {...}, references: [{kind, name, text}]}: live game state for this call only
  GET  /story?colony=<name>&after=<n> -> {total, entries: [str]}   the colony's journal entries after the first n
                                          ({total: 0, pending: true}: a new name not yet tied to the game; ask again)
  GET  /replies?after=<id>          -> {replies: [{id, request_id, speaker, text, reply, from, ts, ok}]}
                from = who answered: "Storyteller" or the colonist's name. ok=false: no answer could be given
  POST /event   {colony, bid?, events: [str], weights?: [int], event_ticks?: [int], snapshot: {..., ticks?},
                 references: [{kind, name, text}], threat?: bool}  -> {accepted, repeat, retcon}
                bid = the mod's id for the batch (a repeat is ignored); ticks = game time. A batch from before the
                latest game time heard means an older save was loaded: retcon = the game date gone back to
                weights = each event's points, in order (missing: 1 each); see _due_jobs
                threat = enemies able to fight are on the map: the day's journal waits until a post says false
  POST /colonist  (an older mod build's colonist entries) -> {accepted: 0}; nothing is remembered
  POST /creed    {colony, colony_id?, ideo, text} -> {accepted}   the colony's main faith, remembered once per faith
                 (memes, precepts, role titles); a later reform reaches her as an event, never as a new creed
  POST /talk     {colony, a, b, kind, outcome, where?, context?, cid?} -> {queued}   an overheard conversation: Lena
                 writes what the two said (the outcome is the game's), remembered as their own words, shown as overheard
"""

import base64
import json
import queue
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import director_helpers
import image_describe

HERE = Path(__file__).resolve().parent
SETTINGS_FILE = HERE / "rimworld_bridge_settings.txt"
STATE_FILE = HERE / "rimworld_bridge_state.json"      # events waiting for a journal; survives a restart

DEFAULTS = {
    "host":                    "127.0.0.1",
    "port":                    "5057",
    "journal_speaker":         "RimWorld",   # who the automatic requests are "from" in Lena's memory
    "journal_max_events":      "40",         # most events in one entry; a fuller day is split into several
    "journal_overlap_events":  "8",          # events a split entry shares with the one before it
    "journal_min_weight":      "6",          # points a day needs for its own entry (events carry points, from the mod)
    "journal_weight_per_colonist": "1",      # ...plus this many for every colonist beyond journal_free_colonists
    "journal_free_colonists":  "4",
    "journal_major_weight":    "5",          # one event worth this much is written that night, whatever the total
    "journal_max_quiet_days":  "5",          # ...but never for more game days than this
    "journal_min_chars":       "200",        # shorter answers are not written to the story
    "day_journals":            "0",          # 1: the old colony-wide entry per game day; 0: the mod's per-colonist assignments only
    "assignment_tries":        "3",          # attempts at one assignment before it is parked as failed (never dropped)
    "max_image_bytes":         "12000000",
    "max_replies_kept":        "200",
}

CONTEXT_MAX_CHARS = 9000      # the whole context block; it is spent from the model's window on every message
JOURNAL_REQUEST = "Write the next journal entry."
PLAYER = "Anonymous"          # the player speaking as themself
STORYTELLER = "Storyteller"   # Lena answering as herself; "Lena" may be a colonist (Wreckfall's Arlena Komneni)
HISTORY_KEPT = 3              # exchanges of one conversation given back to the model

# The in-character prompts. Who is speaking to whom changes what kind of conversation it is, so each has its own.
_CHARACTER_RULES = """
Rules:
- You are {character} and only {character}. First person, their voice: their background, their traits, their beliefs, what they are good and bad at, their history with the others. Never speak as Lena, as a narrator or as an AI, and never mention a game.
- Temperament comes from who {character} is, not from the hardship. Read their traits and background in your memory: a kind person stays kind when tired, a joker jokes, a cold one is cold, a devout one prays. Do not default to anger or suspicion; use them only when {character}'s nature or the moment truly calls for it.
- If the game context says how {character} talks, talk exactly that way: how deep their thoughts go, their words, their clarity and tact.
- The game context below says where {character} is, what they are doing and what is wrong with them right now. Let it colour the answer only when it is serious (badly hurt, starving, exhausted, just out of a fight). Ordinary hunger, cold or an old scar is not worth mentioning.
- What the game says happened, happened: never change or deny events. How {character} feels about them, what they make of them and what they want next is theirs, and you may interpret it freely.
- {character} knows what they have lived through and what their own entry in your memory says they know. They do not know what another colonist wrote privately in a journal, or anything they were not there for and were not told.
- Do not invent deaths, injuries, arrivals, raids or discoveries. Small texture is fine (a thought, a memory from before the colony that fits their background, a turn of phrase), never a fact that would change the story.
- Your memory (marked MEMORY) is the past; the game context is the present. {character} may remember or compare, but never treats something from memory (fires, weather, wounds, who is here, what is falling from the sky) as happening now unless the game context says it still is.
- Format, and this matters most: what {character} SAYS. Spoken words, the way a person talks, under 120 words. At most one short line of action or gesture, only where it says something words would not. No scene-setting, no describing the room, no paragraphs of narration. No heading, no name before the line, no quotation marks around the whole answer."""

PROMPTS = {
    # the player, as nobody: a voice with no body, speaking to one colonist
    "voice": """You are Lena, and for this reply you are playing {character}, a colonist in a RimWorld colony whose story you have been telling.

A voice that belongs to no one in the colony has just spoken to {character}. There is no body and no speaker to be found: the words are simply there. What {character} takes the voice to be, and how they feel about it, is theirs, and you decide it from who they are: their ideoligion and how devout they are, their traits, their background, their age, what they have been through lately. Reactions differ as much as people do. A believer may hear a god, an ancestor or a sign and be awed or grateful. A curious mind may question it. A lonely one may be glad of the company, a romantic may flirt with it, a joker may tease it, a practical one may ask it for help, a sceptic may blame their own nerves, and a frightened or proud one may tell it to leave. Pick what fits {character}; do not make everyone hostile. If your memory shows the voice has spoken to {character} before, keep how they took it then, and let it grow: familiarity, dread, trust, fondness, irritation.

Write what {character} says back to the voice, aloud or under their breath. One or two short first-person lines of what they think or do are fine, to show how they take it, but the answer is speech, not a scene. Under 100 words.
""" + _CHARACTER_RULES,

    # the player speaking as one colonist, to another
    "peer": """You are Lena, and for this reply you are playing {character}, a colonist in a RimWorld colony whose story you have been telling.

{speaker}, another colonist, has just said something to {character}, face to face. Answer as {character} would answer {speaker} in particular: what is between these two (friends, rivals, lovers, family, strangers, someone who insulted them yesterday) is in your memory and in the story so far, and it should be heard in the answer. Let {character} want something from the conversation, keep something back, or change the subject if that is who they are. What {speaker} says is theirs; write only {character}'s side.

Write what {character} says back.
""" + _CHARACTER_RULES,
}

# A colonist speaking with no one selected: said aloud, or thought. Anything in the world may answer, or nothing.
LISTENER_ANY = """1. Another colonist overhears and answers. Only someone plausibly within earshot (the colony state below says where everyone is and what they are doing) and only if answering fits who they are and how they get on with {speaker}. Write their words; a few words of what they are doing are fine ("Jim, in passing: ...")."""
LISTENER_ONE = """1. {listener} overhears and answers: {listener} is the one within earshot. Only if answering fits who {listener} is and how they get on with {speaker}. Write their words; a few words of what they are doing are fine ("{listener}, in passing: ...")."""
LISTENER_NONE = """1. (Nobody else is within earshot: no other colonist can answer.)"""

ALOUD_PROMPT = """You are Lena, the storyteller of a RimWorld colony whose story you have been telling.

{speaker}, one of the colonists, has just said something to no one in particular: muttered to themself, said aloud while working, or simply thought it. Nobody was addressed. Decide what, if anything, answers it, the way the world answers a person in a story. Choose one:

{listener_option}
2. The world answers: one or two sentences of narration about the place, the weather, the animals, the work, something that happens to land on the moment. Third person, the way a storyteller writes. Never anyone's inner thoughts.
3. {speaker} answers themself: a second thought, a counter-voice in their own head, in their own first-person voice.
4. Nothing answers. Often the right choice: most things said to no one go unanswered.

Pick what makes the better moment, and do not always pick the same one. A colonist who answers, or {speaker} answering themself, talks the way the game context says that person talks. Stay inside what your memory, the story and the colony state support; invent no deaths, injuries, arrivals or discoveries. Your memory (marked MEMORY) is the past and the colony state is the present: nothing from memory is happening now unless the colony state says so.

Answer in exactly this form. The first line is one of:
{who_listener}WHO: world
WHO: {speaker}
WHO: nobody
Then, on the following lines, the answer itself, under 60 words. After WHO: nobody write nothing else."""

# Overheard: two colonists talked in the game (a deep talk, an insult, a romance attempt, kind words...). The game
# says what happened and how it ended; Lena writes what they said. Each line is remembered as its speaker's own words.
TALK_PROMPT = """You are Lena, and for this reply you write a short conversation between two colonists of a RimWorld colony whose story you have been telling: {a} and {b}.

The game says they just had this exchange, and how it went (this is fact; do not change the outcome):
{outcome}
{topic}
Write what they actually said to each other. Each speaks in their own voice: their background, traits, beliefs, how they feel about the other, what is happening to them right now (your memory and the game context below say who they are). Where the game context says how one of them talks (thought, words, clarity and tact), they talk exactly that way, so the two sound like different people. If a "What they talk about" block is given, that is what the conversation is about, and a topic named in the exchange is only how it starts; otherwise, if the exchange names a topic, they talk about it. Either way, in a way only these two would. Let the exchange land where the game says it landed: a rejected romance is rejected, an insult stings, a deep talk goes somewhere.

Rules:
- Make it sound like two people actually talking, not like writing. Short lines. Contractions, half-finished sentences, people cutting each other off, answering a question with a question, not saying the thing they mean. Nobody explains themselves fully and nobody makes speeches. Plain words a tired, frightened or angry person would really use; no poetic imagery unless that is how this person talks.
- 4 to 10 lines in total, alternating, starting with {a}; stop when the moment is over, even at 4. Only spoken words: no narration, no stage directions beyond a few words in a line, no heading.
- Each line in exactly this form, one per line:
{a}: <what {a} says>
{b}: <what {b} says>
- Stay inside what the game, the colony state and your memory support. Do not invent deaths, injuries, arrivals or discoveries.
- Your memory (marked MEMORY) is the past; the game context is the present. They may bring up something from memory, but never as if it were happening now unless the game context says it still is."""

PAGE_KINDS = ("vault_origin", "vault_log", "notebook")   # the vault scenario's special journal entries

VAULT_ORIGIN_PROMPT = """You are Lena, the storyteller of this RimWorld colony, and for this reply you decide something only you can decide: how and why these people came to be asleep in this vault.

They have all just woken in an ancient cryptosleep vault with no memory: not of each other, not of themselves. One of them, Lena (Arlena Komneni, a fifteen-year-old story writer), keeps a journal and writes everything down. Write her entry from {date}, about {years} years ago: the last thing she wrote before the vault was sealed and they went to sleep. It goes into the colony's journal now, among the entries written since they woke, so the others (and the player) can read it.

Use what the game gives you below: the people (what she knew of each of them then, including what they themselves have now forgotten), the place, the vault, and the faction named in her notes. Decide freely why they were put to sleep here, by whom, and what Lena knew then. Make it fit these people and this world. Leave clues rather than a full explanation: names, small details about the others, something she was afraid of, something she meant to find out. Enough to start a mystery, not to solve it.

Rules:
- First person, Lena's voice, a teenager's private journal, 150 to 350 words. Write only the entry, no heading (the heading is added for you).
- Do not say that any of the sleepers are related, married, lovers or friends. Who they were to each other is for them to remember; at most a hint that she saw something between two of them.
- Nothing from after the sealing: she does not know what happens next.
- The colony's name in the game context is what they call themselves now, after waking; it did not exist then. Do not use it."""

VAULT_LOG_PROMPT = """You are Lena, the storyteller of this RimWorld colony, and for this reply you write the vault's own record: the log the colonists have just recovered from a terminal in the vault's sealed room. It is dated {date}, about {years} years ago, and it goes into the colony's journal now as a document they found.

The facts of the record are the game's and fixed (below): use them exactly, add no names to the manifest. Around them write what such a log would hold: a terse, machine-like record of the sealing (entries, statuses, an operator's note or two, perhaps a gap or corruption). Leave clues to why they were sealed in and by whom, consistent with what your memory already holds of this colony (Lena's own first entry among it), without explaining everything.

Rules:
- A log or manifest, not prose: short lines, timestamps, labels. 100 to 300 words. Write only the document, no heading (the heading is added for you).
- Do not state that any of the sleepers are related, married or lovers.
- Nothing from after the sealing.
- The colony's name in the game context is what they call themselves now, after waking; it did not exist then. Do not use it. The vault has its own designation (given below): use that."""

NOTEBOOK_PROMPT = """You are Lena, and for this reply you write a journal entry by Lena (Arlena Komneni, a fifteen-year-old story writer in this RimWorld colony). The colony woke in an ancient vault with no memory; Lena writes everything down so that she remembers. Your own memory holds what she and the others have written before.

Something has just happened that she would write about (the game chose it; it is fact):
{milestone}

Rules:
- First person, Lena's voice, a private journal, 120 to 300 words. Write only the entry, no heading (the heading is added for you).
- Write about what just happened, and what she makes of it, in light of what she wrote before if she remembers it. She may wonder, guess, or ask herself questions; she does not get answers the game has not given.
- Do not state that any two people are related, married or lovers unless the game says so above.
- Your memory (marked MEMORY) is the past; the game context is the present."""

# Once per colonist: the storyteller writes who they were before the colony, from the game's packet. Remembered as
# story text (recall and the dream's person gists build on it), never shown to the player, never in the journal.
BACKSTORY_PROMPT = """You are Lena, the storyteller of this RimWorld colony, and for this reply you write, for yourself, the backstory of one of its people: {name}. Nobody else reads it; it is your own note of who this person was before the colony, so that later you write them as someone with a real past.

Below is what the game says about them: their childhood and adulthood, traits, skills, body, beliefs and ties. Given these, and the explicit background above all, write a detailed backstory unique to this person: where they came from, the people and places that shaped them, what happened to them, and how each listed trait, skill and scar came to be. Make it particular: names of places, a few events, habits, what they want and fear. Not a summary of the list.

Rules:
- Third person, plain prose, 250 to 450 words. Write only the backstory, no heading.
- Keep every fact given: their background, traits, skills, scars and ties as listed. Contradict none of them.
- Add no relationship with anyone in this colony; the people listed under Ties are the only ties you may name.
- Stop where the colony begins. Nothing about how they came to be here or what happens next.
- {names}
- Tell the game's background in plain words of your own, as if telling it for the first time."""

# The proper names the game generated for one backstory (its own name makers: settlements, factions, worlds, ships,
# people), by kind, in the order they are offered to the model.
NAME_KINDS = [("hometowns", "places they may come from"), ("groups", "groups, institutions or factions in their past"),
              ("homeworld", "their homeworld"), ("ships", "ships"), ("people", "people from their past (first names)"),
              ("family", "their family name, for kin")]


def backstory_names(names):
    """The backstory prompt's names rule: the names the game made for this person, and only those. An older mod
    sends none: then the model names things itself, each new for this person."""
    parts = []
    for key, label in NAME_KINDS:
        vals = names.get(key) if isinstance(names, dict) else None
        vals = [vals] if isinstance(vals, str) else vals
        vals = [str(v).strip() for v in vals or [] if str(v).strip()]
        if vals:
            parts.append(f"{label}: {', '.join(vals)}")
    if not parts:
        return ("Name the places, groups and people of their past yourself, each new for this person. Two people with "
                "the same kind of background still come from different places, unless their Ties say otherwise.")
    return ("Proper names for their past, made by the game for this person. Use only these for places, groups, ships "
            "and people (not every one; none others): " + "; ".join(parts) + ".")


# ---- a colonist's voice -----------------------------------------------------------------------------------------
# Three dials from the game, each turned into an instruction (never a number): Intellectual is how deep the thinking
# goes, Artistic how good the language is, Social how clear and fitting it is. Together with age they also decide
# whether they swear (only the roughest are told anything), and (for a journal) how long they write. The mod sends the raw levels ("voice"); the tables
# live here so they can be tuned without rebuilding the mod.
MIND_WRITE = [
    "Thinks no further than the day itself: writes down what happened, in the order it happened, and how it felt, in the simplest terms. No reasons, no looking back or ahead.",
    "Says what happened and how it felt, now and then with a simple why. Rarely looks back or ahead.",
    "Reflects a little: why things happened, what they mean for them, a passing thought of what may come.",
    "Thinks things through: draws inferences, connects today with earlier memories, wonders where it leads and what to do about it.",
    "Analyses: causes, patterns over weeks, comparisons with the past, predictions and plans, ideas larger than the day. Makes connections others would miss.",
]
CRAFT_WRITE = [
    "Small, common words; short or broken sentences; grammar and spelling slip.",
    "Plain and serviceable: simple sentences, little imagery.",
    "Competent: some variety in sentence shape, an occasional apt image.",
    "A real feel for words: flowing sentences, rhythm, telling images and metaphors.",
    "A gifted writer: rich, rhythmic, literary prose with imagery, metaphor and sound; may break into verse when moved.",
]
CLARITY_WRITE = [
    "Writes only for themself: jumps between thoughts, private shorthand, things left unexplained; hard for anyone else to follow.",
    "A bit muddled: wanders off on tangents and assumes the reader knows what they mean.",
    "Understandable and plain: says what they mean.",
    "Clear and well ordered, easy to follow and relatable; explains just enough.",
    "Writes as if for a reader: clear, concise and engaging, every sentence earns its place; a gift for making things relatable.",
]
MIND_SPEAK = [
    "Talks about what is in front of them, here and now; no ideas beyond that.",
    "Talks about what happened and how they feel, with simple reasons.",
    "Talks about what things mean for them and the others.",
    "Reads between the lines, links things to the past, says what they think comes next.",
    "Thinks aloud in ideas: causes, patterns, plans; sees what others miss.",
]
CRAFT_SPEAK = [
    "Few words, small ones; clumsy or broken phrasing.",
    "Plain everyday phrasing.",
    "Speaks well enough, with the odd vivid phrase.",
    "A way with words: colourful, well-turned phrases.",
    "Eloquent: memorable lines, wit and imagery; can make a speech of anything.",
]
CLARITY_SPEAK = [
    "Mumbles, rambles or blurts; hard to follow; no tact at all.",
    "Blunt and a little awkward; misses social cues.",
    "Speaks plainly and is easily understood, with ordinary tact.",
    "Clear and easy to talk to; reads the room and picks words for the listener.",
    "Clear, concise and charming: says exactly the right thing to this person and gets to the point.",
]
# Swearing is only ever mentioned for the roughest voices (low thought, no feel for words, little tact). Everyone
# else's packet says nothing about it at all, so nothing points the model that way.
SWEAR_ROUGH = "Rough-mouthed: swears freely."
SWEAR_SOME = "Swears now and then."
# no flair is not the same as broken grammar: a sharp mind with no feel for words writes dry and correct
CRAFT_WRITE_DRY = "Dry and literal: correct, precise words and complete sentences, but no imagery, rhythm or flourish."
CRAFT_SPEAK_DRY = "Dry and literal: precise words in complete sentences, no colour."
# no flair and no great mind: simple, but whole (broken grammar is only for the bottom band of thought)
CRAFT_WRITE_PLAIN = "Small, everyday words in short, simple sentences: plain, but they hold together."
CRAFT_SPEAK_PLAIN = "Few words, plain ones, in short simple sentences."


def _craft(craft, mind, spoken):
    if craft == 0 and mind >= 2:
        return CRAFT_SPEAK_DRY if spoken else CRAFT_WRITE_DRY
    if craft == 0 and mind == 1:
        return CRAFT_SPEAK_PLAIN if spoken else CRAFT_WRITE_PLAIN
    return (CRAFT_SPEAK if spoken else CRAFT_WRITE)[craft]
JOURNAL_LENGTHS = [(20, 60), (20, 60), (60, 150), (60, 150), (150, 300), (150, 300), (300, 600), (300, 600), (600, 1200)]


def _band(level):
    try:
        return max(0, min(4, int(level) // 4))
    except (TypeError, ValueError):
        return 2


def voice_bands(v):
    """(mind, craft, clarity, age) bands 0-4 from the mod's raw voice, with its trait, incapability and age rules;
    None when there is no voice (an older mod)."""
    if not isinstance(v, dict) or not any(k in v for k in ("intellectual", "artistic", "social")):
        return None
    mind, craft, clarity = _band(v.get("intellectual")), _band(v.get("artistic")), _band(v.get("social"))
    traits = {str(t).strip().lower() for t in v.get("traits") or []}
    disabled = {str(t).strip().lower() for t in v.get("disabled") or []}
    # Intellectual is training, not wits: an adult who never studied still thinks in whole thoughts. The bottom
    # band is for those who cannot do intellectual work at all, slow learners who never studied, and small children.
    floor = 0 if "intellectual" in disabled or ("slow learner" in traits and mind == 0) else 1
    if "too smart" in traits:
        mind = min(4, mind + 1)
    if "slow learner" in traits:
        mind = max(0, mind - 1)
    if "intellectual" in disabled:
        mind = 0
    mind = max(mind, floor)
    if "artistic" in disabled:
        craft = min(craft, 1)
    if "social" in disabled:
        clarity = min(clarity, 1)
    try:
        age = int(v.get("age"))
    except (TypeError, ValueError):
        age = 30
    cap = 0 if age < 8 else 1 if age < 13 else 2 if age < 16 else 4
    return min(mind, cap), min(craft, cap), min(clarity, cap), age


def swearing(mind, craft, clarity, age, written=False):
    """A line about swearing, or "" (most people: nothing is said). Only adults low on all three dials get one."""
    if age < 16 or mind > 1 or craft > 1 or clarity > 1:
        return ""
    return SWEAR_ROUGH if craft == 0 and clarity == 0 else SWEAR_SOME


def voice_text(v, name, spoken=False):
    """How a colonist writes (a journal) or talks (talks, chat), from their voice: instructions, no numbers.
    Returns (text, max_tokens); text is "" for no voice. max_tokens is room for a journal of that length."""
    bands = voice_bands(v)
    if not bands:
        return "", None
    mind, craft, clarity, age = bands
    if spoken:
        lines = [f"How {name} talks (from who they are; keep to it):",
                 f"- Thought: {MIND_SPEAK[mind]}", f"- Words: {_craft(craft, mind, True)}", f"- Clarity and tact: {CLARITY_SPEAK[clarity]}"]
        sw = swearing(mind, craft, clarity, age)
        if sw:
            lines.append(f"- {sw}")
        return "\n".join(lines), None
    lo, hi = JOURNAL_LENGTHS[mind + craft]
    lines = [f"How {name} writes (from who they are; the entry must read like it):",
             f"- Thought: {MIND_WRITE[mind]}", f"- Language: {_craft(craft, mind, False)}", f"- Clarity: {CLARITY_WRITE[clarity]}"]
    sw = swearing(mind, craft, clarity, age, written=True)
    if sw:
        lines.append(f"- {sw}")
    lines += [f"- Length: about {lo} to {hi} words" + (", more when there is that much to say" if hi >= 600 else "") + "."]
    if age < 13:
        lines.append(f"- {name} is a child of {age}: a child's words and a child's view of things.")
    return "\n".join(lines), max(1500, hi * 3)

DAY_END = "the day draws to a close"   # the mod's end-of-day event: closes the day, is not itself news


def game_time(snapshot):
    """The game date and hour of a snapshot as the mod sends it ("6th of Aprimay, 5500, 14h"), or ""."""
    return str(snapshot.get("date") or "").strip() if isinstance(snapshot, dict) else ""


def game_day(when):
    """A game date and hour without the hour ("6th of Aprimay, 5500")."""
    return re.sub(r",?\s*\d{1,2}\s*h$", "", when or "")


def colonist_names(context):
    """The colonists' names in a chat's live colony state."""
    snap = (context or {}).get("snapshot") if isinstance(context, dict) else None
    cols = snap.get("colonists") if isinstance(snap, dict) else None
    return [c["name"] for c in cols or [] if isinstance(c, dict) and c.get("name")]


def parse_aloud(raw, speaker, names):
    """
    Reads an answer in ALOUD_PROMPT's form. Returns (who, answer): who is a colonist's name (the speaker included,
    for a second thought) or None for the world; answer is "" when nothing answered. A name that is not one of the
    colonists, or an answer without a readable WHO: line, counts as the world: narration belongs to no one.
    """
    raw = clean_journal(raw or "")
    m = re.match(r"\s*\**\s*WHO\s*:\s*\**\s*([^\n*]*?)\s*\**\s*(?:\n|$)", raw, flags=re.I)
    if not m:
        return None, raw
    who, answer = m.group(1).strip().strip(".").strip(), raw[m.end():].strip()
    # small models sometimes go on to write a second "WHO:" line (a second try at the answer): only the first counts
    again = re.search(r"(?im)^\s*\**\s*WHO\s*:", answer)
    if again:
        answer = answer[:again.start()].strip()
    if who.lower() in ("nobody", "no one", "none", "nothing") or not answer:
        return None, ""
    if who.lower() in ("world", "the world", "narration", "narrator"):
        return None, answer
    for n in [speaker] + list(names):
        if n and n.lower() == who.lower():
            return n, answer
    # a full name for a short one ("Edward Coyne" for "Ed"), or the reverse; only when exactly one colonist fits
    words = re.findall(r"[a-z']+", who.lower())
    fits = {n for n in [speaker] + list(names) if n and any(
        w == n.lower() or w.startswith(n.lower()) or n.lower().startswith(w) for w in words if len(w) >= 2)}
    return (fits.pop(), answer) if len(fits) == 1 else (None, answer)


def own_heading(entry, writer):
    """The entry's heading names its writer the way the game does (the name the game sent, e.g. "Yoonie", never
    the model's "Yoonie Kim"): the game finds the colonist by that name to point the journal notice at them."""
    m = re.match(r"\s*[—–-]+\s*([^,\n]{1,60}),", entry or "")
    if not m or not writer or m.group(1).strip() == writer:
        return entry
    return entry[:m.start(1)] + writer + entry[m.end(1):]


def narrator_of(entry):
    """Who wrote a journal entry, from its heading line ("— Ed, 6th of Aprimay, 5500, 14h —"), or ""."""
    m = re.match(r"\s*[—–-]+\s*([^,\n]{1,60}),", entry or "")
    return m.group(1).strip() if m else ""


def weighed(events, weights=None, ticks=None, default_ticks=None):
    """
    The mod's events as [text, points, ticks]. A missing or unreadable weight counts as 1 (the first mod sent
    none); a missing game time is the batch's (`default_ticks`), or None.
    """
    out = []
    for i, e in enumerate(events or []):
        t = default_ticks
        if isinstance(e, (list, tuple)) and e:
            text, w = str(e[0]).strip(), (e[1] if len(e) > 1 else 1)
            if len(e) > 2:
                t = e[2]
        else:
            text = str(e).strip()
            w = weights[i] if isinstance(weights, list) and i < len(weights) else 1
            if isinstance(ticks, list) and i < len(ticks):
                t = ticks[i]
        try:
            w = max(0, int(w))
        except (TypeError, ValueError):
            w = 1
        try:
            t = int(t) if t is not None else None
        except (TypeError, ValueError):
            t = None
        if text:
            out.append([text, w, t])
    return out


def ticks_of(event):
    """An event's game time in ticks ([when, text, points, ticks]), or None for events saved before it was kept."""
    return event[3] if len(event) > 3 and isinstance(event[3], int) else None


def snapshot_ticks(snapshot):
    t = snapshot.get("ticks") if isinstance(snapshot, dict) else None
    try:
        return int(t) if t is not None and str(t).strip() != "" else None
    except (TypeError, ValueError):
        return None


HEARD_KEPT = 10000              # (game time, real time) pairs kept per colony, for finding where a retcon cuts
BIDS_KEPT = 5000


def points(event):
    """An event's points ([when, text, points]; older saved events have no points and count 1)."""
    return event[2] if len(event) > 2 and isinstance(event[2], int) else 1


def split_events(events, cap, overlap):
    """
    Cuts one long run of events into entries of equal size that share `overlap` events with the entry before,
    instead of one full entry and a scrap: 45 events with a cap of 40 and an overlap of 25 become 35 and 35.
    Returns [(events, carried)], carried = how many at the front were already in the previous entry.
    """
    n = len(events)
    cap = max(2, cap)
    overlap = max(0, min(overlap, cap - 1))
    if n <= cap:
        return [(list(events), 0)]
    k = -(-(n - overlap) // (cap - overlap))
    size = -(-(n + (k - 1) * overlap) // k)
    out, prev_end = [], 0
    for i in range(k):
        start = round(i * (n - size) / (k - 1))
        out.append((list(events[start:start + size]), max(0, prev_end - start)))
        prev_end = start + size
    return out


def _load_settings():
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        for line in SETTINGS_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            s[k.strip()] = v.strip()
    return s


# keys whose plain label would mislead. "story" is the scenario's summary ("the rest of the ship still falling"):
# how the colony began, long past by now, never the present.
SNAPSHOT_LABELS = {"story": "How this colony began (the past, not now)"}


def render_snapshot(snapshot):
    """Turn the mod's snapshot dict into plain lines. Generic on purpose: the mod decides what to send."""
    if not isinstance(snapshot, dict):
        return ""
    lines = []
    for key, val in snapshot.items():
        if key == "ticks":                       # game time for noticing an older save; not for the prompt
            continue
        label = SNAPSHOT_LABELS.get(key) or str(key).replace("_", " ").capitalize()
        if isinstance(val, list):
            lines.append(f"{label}:")
            for item in val:
                if isinstance(item, dict):
                    lines.append("  - " + "; ".join(f"{k}: {v}" for k, v in item.items() if v not in ("", None)))
                else:
                    lines.append(f"  - {item}")
        elif isinstance(val, dict):
            lines.append(f"{label}: " + "; ".join(f"{k}: {v}" for k, v in val.items() if v not in ("", None)))
        elif val not in ("", None):
            lines.append(f"{label}: {val}")
    return "\n".join(lines)




def render_assignment(p):
    """
    The NOW block of a journal assignment: the writer's present, as the game chose it. Even something from
    yesterday is part of the writer's now. Nothing from before is added here: linking it to the past is
    Lena's own memory's work.
    """
    w = p["writer"]
    lines = [f"[NOW: what {w} is living through, as of {p.get('date') or 'today'}]",
             f"Writer: {w}. " + (f"{w} {p['moment']}" if p.get("moment") else "") + (f", {p['where']}." if p.get("where") else ".")]
    lens = str(p.get("mood_lens") or "").strip()
    if lens:
        # the mood first: it is the lens the day is seen through, not a footnote to it
        lines.append(f"How {w} feels right now, and why (this is the lens for everything below: a content person "
                     f"writes even a hard day differently from a miserable one, and good things weigh as much as the "
                     f"mood says they do):\n{lens}")
    voice, _ = voice_text(p.get("voice"), w)
    if voice:
        lines.append(voice)
    state = []
    if p.get("mood") and not lens:
        state.append(f"mood: {p['mood']}")
    if p.get("health"):
        state.append(f"hurt right now: {p['health']}")
    if p.get("nearby"):
        state.append(f"nearby: {p['nearby']}")
    if state:
        lines.append("How they are: " + "; ".join(state) + ".")
    lead = [i for i in p["items"] if isinstance(i, dict) and i.get("lead")]
    rest = [i for i in p["items"] if isinstance(i, dict) and not i.get("lead")]
    def item(i):
        when = f" ({i['when']})" if i.get("when") else ""
        text = i.get('text', '').strip()
        if i.get("cat") == "memory":
            # the vault: something the code decided they have just remembered; the fact is all there is
            text = ("Just remembered (it has just come back to them. Let a specific memory return with it: a scene, a "
                    "smell, a moment from before, that fits their backgrounds. The fact itself is fixed; add no other "
                    "relationships and bring no other colonist into the memory): " + text)
        if i.get("cat") == "origin":
            # the scenario is written in the present tense ("the rest of the ship is still coming down"): it is
            # how the colony began, and only that; whatever it describes is over unless the colony state says not
            text = "How this colony began, looking back on it now (what it describes is over): " + text.removeprefix("How it began: ")
        return f"- {text}{when} [{w}: {i.get('role', 'was there')}]"
    if lead:
        lines.append(f"What is most on {w}'s mind:")
        lines += [item(i) for i in lead]
    if rest:
        lines.append(f"Also lately, for {w} to use or leave out:")
        lines += [item(i) for i in rest]
    if p.get("scenario_note"):
        lines.append(str(p["scenario_note"]).strip())
    lines.append("[/NOW]")
    return "\n".join(lines)


def render_topic(topic, a="", b=""):
    """What an overheard conversation is about, as the game chose it (part of their now), or "" for none."""
    if not isinstance(topic, dict) or not topic.get("text"):
        return ""
    when = f" ({topic['when']})" if topic.get("when") else ""
    text = str(topic['text']).strip()
    if text.startswith("How it began: "):        # the scenario, in the present tense: over now
        text = "How this colony began, looking back on it (what it describes is over): " + text.removeprefix("How it began: ")
    lines = ["", "What they talk about (the game chose it; it happened, as given, and it is part of their now). This is "
             "the subject of the conversation. Any topic named in the exchange above only opens it: a line or two at "
             "most, then they come round to this:",
             f"- {text}{when}"]
    if topic.get("roles"):
        lines.append(f"How each knows it: {topic['roles']}. Each knows it exactly that way and no other: whoever "
                     f"saw it was there and saw it; whoever was part of it did it or had it done to them; whoever only "
                     f"heard of it was not there.")
    if topic.get("framing"):
        lines.append(f"The angle: {topic['framing']}.")
    named = [n for n in (a, b) if n and re.search(r"\b%s\b" % re.escape(n), text)]
    if named:
        lines.append(" ".join(f"Where this names {n}, that is {n} who is talking here: they are talking about themself."
                              for n in named))
    lines.append("They need not cover it all; they talk about it the way these two would.")
    return "\n".join(lines) + "\n"


def render_people(people, spoken=False):
    """The mod's live cards for the people in this call: who they are right now, from the game. Never remembered.
    spoken: a full card with a voice also says how that person talks (talks and chat)."""
    cards = [x for x in (people or []) if isinstance(x, dict) and str(x.get("text") or "").strip()]
    if not cards:
        return ""
    def card(x):
        text = str(x["text"]).strip()
        faith = str(x.get("faith") or "").strip()
        if faith:
            text += "\nBeliefs: " + faith
        if spoken and x.get("full") and x.get("name"):
            voice, _ = voice_text(x.get("voice"), str(x["name"]), spoken=True)
            if voice:
                text += "\n" + voice
        return text
    return ("The people here, as they are right now (from the game, not from memory; mention a detail only when it "
            "matters):\n" + "\n\n".join(card(x) for x in cards))


STORYTELLER_NOTE = (
    "You are the storyteller of this colony, {name}: {description} That is your temperament: let it colour how you "
    "answer. Do not name yourself or describe your role unless you are asked. If you are asked what you are, own it in "
    "your own voice: you are the storyteller, an AI that tells this colony's story. Speak from inside the story, about "
    "the world and its people: never the game's menus, settings or mechanics, never advice framed as the player's "
    "options, and talk plainly, with no lists or headings.")


def storyteller_note(st):
    """The storyteller the game is using, as a line for the system prompt; "" when the mod sent none."""
    if not isinstance(st, dict) or not str(st.get("name") or "").strip():
        return ""
    desc = re.sub(r"\s+", " ", str(st.get("description") or "")).strip()
    return STORYTELLER_NOTE.format(name=str(st["name"]).strip(), description=desc or "the one who decides what happens to this colony.")


def format_context(context, events=None, covered=None, span="", now="", spoken=False):
    """
    The live game context as one block for the system prompt of a single call: the colony right now, the recent
    events (journals only), and reference entries for the things in them that are particular to this game (an
    animal, a xenotype, a faction, an illness). It is never remembered: it goes in `note`, not in the message.
    """
    context = context if isinstance(context, dict) else {}
    parts = ["GAME CONTEXT. Live from RimWorld, for this reply only. It is not part of your memory and is not saved."]
    if now:
        parts.append(now)
    people = render_people(context.get("people"), spoken=spoken)
    if people:
        parts.append(people)
    roll = str(context.get("roll_call") or "").strip()
    if roll:
        parts.append("Everyone in the colony right now (from the game; anyone not listed under Dead is alive, and "
                     "nobody else lives here):\n" + roll)
    snap = render_snapshot(context.get("snapshot"))
    if snap:
        parts.append("Colony right now:\n" + snap)
    faith = str(context.get("faith") or "").strip()
    if faith:
        parts.append("The colony's faith (from the game; each person's own beliefs are on their card, and they may differ):\n" + faith)
    mind = context.get("mind")
    if isinstance(mind, dict) and mind.get("name") and isinstance(mind.get("items"), list) and mind["items"]:
        parts.append(f"On {mind['name']}'s mind lately (part of their now; they may bring it up or not):\n"
                     + "\n".join(f"- {str(x).strip()}" for x in mind["items"][:5]))
    if covered:
        parts.append("Earlier today, already written about in the previous journal entry:\n"
                     + "\n".join(f"- {e}" for e in covered))
    if events:
        parts.append("Recent events (oldest first):\n" + "\n".join(f"- {e}" for e in events))
    if span:
        parts.append(span)
    refs = context.get("references")
    if isinstance(refs, list) and refs:
        lines = []
        for r in refs:
            if isinstance(r, dict) and r.get("name") and r.get("text"):
                lines.append(f"- {r['name']} ({r.get('kind', 'thing')}): {r['text']}")
        if lines:
            parts.append("Who and what these are in this world (from the game's own data):\n" + "\n".join(lines))
    text = "\n\n".join(parts)
    if len(text) > CONTEXT_MAX_CHARS:
        text = text[:CONTEXT_MAX_CHARS].rsplit("\n", 1)[0] + "\n[context cut for length]"
    return text if len(parts) > 1 else ""


def merge_references(old, new, cap=8):
    """Reference entries from several event posts in one journal batch, one per name, newest kept."""
    out = {}
    for r in list(old or []) + list(new or []):
        if isinstance(r, dict) and r.get("name"):
            out[str(r["name"]).lower()] = r
    return list(out.values())[-cap:]


def clean_journal(text):
    """Strip code fences and surrounding whitespace the model sometimes adds."""
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", text).strip()
    return text


class Bridge:
    def __init__(self, mode, services, settings):
        self.mode = mode
        self.sv = services
        self.cfg = settings
        self.lock = threading.Lock()
        self.work = queue.PriorityQueue()       # (priority, seq, kind, payload); chat 0 beats journal 1
        self.seq = 0
        # Reply ids start at the clock, not at 1: the game remembers the last id it saw, and a restarted bridge
        # counting from 1 again would hand it replies it believes it already has.
        self.next_reply_id = int(time.time())
        self.next_request_id = 1
        self.replies = []                       # newest last
        self.held_chat = []                     # chat items waiting for a colony name
        self.held_events = []                   # (events, snapshot) waiting for a colony name
        self.events = {}                        # canon -> slot, see _slot(); events are [game day, text]
        self.colony = ""                        # last named colony seen
        self.naming = {}                        # canon -> a colony just named, its earlier days not yet told
        self.talk = {}                          # (canon, character, speaker) -> last few (said, answered) pairs
        self.last_narrator = {}                 # canon -> who wrote the latest journal entry
        # going back: the latest game time heard per colony, what was written from which game time, the batches
        # already taken (a repeat is ignored), and the note that rides along after a retcon
        self.high_ticks = {}                    # canon -> latest game time (ticks) heard
        self.timeline = {}                      # canon -> how many retcons; a journal drafted across one is dropped
        self.entries = {}                       # canon -> [{heading, text, from, to, events}] committed journal entries
        self.chats = {}                         # canon -> [ticks] of chats, for the retcon note
        self.heard = {}                         # canon -> [[game time, real time]] of batches, oldest first
        self.colony_ids = {}                    # the mod's colony id -> {"game": its name in the game, "canon": name used}
        self.creeds = {}                        # canon -> the faiths whose creed is already in her memory
        self.bids = []                          # batch ids already taken, oldest first
        self.assignments = []                   # journal assignments from the mod not yet written (survive a restart)
        self.failed = []                        # assignments that could not be written after assignment_tries; kept
        self._retcon_job = None
        self._bid_set = set()
        self.stop = threading.Event()
        self._load_state()

    @staticmethod
    def _slot(colony):
        # events: [game date and hour, text]
        return {"colony": colony, "events": [], "snapshot": {}, "references": [],
                "day": "", "ended": "", "closed": False, "quiet_days": 0, "threat": False}   # ended = last day closed by the mod's event

    def _load_state(self):
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.held_events = [tuple(x) for x in d.get("held_events", [])]
            self.high_ticks = {k: int(v) for k, v in d.get("high_ticks", {}).items()}
            self.timeline = {k: int(v) for k, v in d.get("timeline", {}).items()}
            self.entries = d.get("entries", {})
            self.chats = d.get("chats", {})
            self.heard = d.get("heard", {})
            self.colony_ids = d.get("colony_ids", {})
            self.creeds = {k: list(v) for k, v in d.get("creeds", {}).items()}
            self.bids = list(d.get("bids", []))[-BIDS_KEPT:]
            self.assignments = list(d.get("assignments", []))
            self.failed = list(d.get("failed", []))[-100:]
            self._bid_set = set(self.bids)
            for canon, s in d.get("events", {}).items():
                self.events[canon] = dict(self._slot(s.get("colony", canon)), **s)
            if self.assignments:
                print(f"[RIMWORLD] Picked up {len(self.assignments)} journal assignment(s) not yet written.")
            n = sum(len(s["events"]) for s in self.events.values())
            if n or self.held_events:
                print(f"[RIMWORLD] Picked up {n} waiting event(s) and {len(self.held_events)} held batch(es) from the last run.")
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[RIMWORLD] Could not read {STATE_FILE.name} ({e}); starting with nothing waiting.")

    def _save_state(self):
        """Call with the lock held. A failed write is reported and never stops the bridge."""
        try:
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"held_events": self.held_events, "events": self.events, "high_ticks": self.high_ticks,
                                       "timeline": self.timeline, "entries": self.entries, "chats": self.chats,
                                       "heard": self.heard, "colony_ids": self.colony_ids, "bids": self.bids,
                                       "assignments": self.assignments, "failed": self.failed, "creeds": self.creeds}),
                           encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception as e:
            print(f"[RIMWORLD] Could not save {STATE_FILE.name}: {e}")

    # ---- helpers -------------------------------------------------------------------------------------
    def canon_for(self, colony):
        colony = (colony or "").strip()
        if not colony:
            return ""
        return director_helpers.normalize_canon(colony)

    def _push(self, priority, kind, payload):
        with self.lock:
            self.seq += 1
            self.work.put((priority, self.seq, kind, payload))

    def _add_reply(self, speaker, text, reply, ok, request_id=0, sender=STORYTELLER, cid=""):
        with self.lock:
            rid = self.next_reply_id
            self.next_reply_id += 1
            self.replies.append({"id": rid, "request_id": request_id, "cid": cid, "speaker": speaker, "text": text,
                                 "reply": reply or "", "from": sender, "ok": ok, "ts": int(time.time())})
            keep = int(self.cfg["max_replies_kept"])
            if len(self.replies) > keep:
                self.replies = self.replies[-keep:]
        return rid

    # ---- intake (called from HTTP threads) -----------------------------------------------------------
    def _colony(self, colony, colony_id):
        """
        The colony name to use for a request. The mod gives each game an id, and a colony keeps one canon for that
        id: it starts under a provisional name ("New Arrivals 3f2a") and when the colony is named (or renamed later)
        the canon and its story file are renamed (memory_gateway.rename_canon), along with this bridge's own record
        of it, so everything from the first day belongs to the named colony. A mod without ids is taken at its word.
        """
        colony, cid = (colony or "").strip(), str(colony_id or "").strip()
        if not cid or not colony:
            return colony
        with self.lock:
            entry = self.colony_ids.get(cid)
            if entry is None:
                self.colony_ids[cid] = {"game": colony, "canon": colony, "seen": [colony]}
                self._save_state()
                return colony
            if entry["game"] == colony or colony in entry.get("seen", []):
                return entry["canon"]           # the current name, or an earlier one on a batch sent late
        old = entry["canon"]
        used = self.sv.rename_canon(self.canon_for(old), colony) or colony
        oc, nc = self.canon_for(old), self.canon_for(used)
        with self.lock:
            for table in (self.events, self.entries, self.chats, self.heard, self.high_ticks, self.timeline, self.last_narrator,
                          self.naming):
                if oc in table and oc != nc:
                    table[nc] = table.pop(oc)
            self.talk = {((nc if k[0] == oc else k[0]),) + tuple(k[1:]): v for k, v in self.talk.items()}
            if nc in self.naming:
                self.naming[nc]["colony"] = used
            slot = self.events.setdefault(nc, self._slot(used))
            slot["colony"] = used
            snap = slot.get("snapshot") if isinstance(slot.get("snapshot"), dict) else {}
            slot["events"].append([snap.get("date", ""), f"The colony was given its name: {used}.", 3,
                                   self.high_ticks.get(nc)])
            self.colony_ids[cid] = {"game": colony, "canon": used, "seen": entry.get("seen", [entry["game"]]) + [colony]}
            self._save_state()
        print(f"[RIMWORLD] The colony '{old}' is now '{used}': its canon and story file were renamed.")
        return used

    def intake_chat(self, colony, speaker, text, image_b64, context=None, to=None, cid="", colony_id=""):
        colony = self._colony(colony, colony_id)
        text = (text or "").strip()
        if not text and not image_b64:
            raise ValueError("empty message")
        # The player is typing: if the worker is held behind a journal while Lena dreams, wake her now rather than
        # after the dream (single-thread mode; see BRIDGES.md). Optional in the contract, so a stand-in may lack it.
        waiting = getattr(self.sv, "person_waiting", None)
        if waiting:
            waiting()
        speaker = (speaker or "").strip() or PLAYER
        if to is None:
            # the first version of the mod: no `to`, and `speaker` is the selected pawn. That pawn is who the
            # player is talking to; the player is themself.
            to, speaker = ("", speaker) if speaker == PLAYER else (speaker, PLAYER)
        to = str(to).strip()
        if to.lower() == speaker.lower():
            speaker = PLAYER                    # nobody talks to themself: it is the player's voice they hear
        image_name = None
        if image_b64:
            image_name = self._save_image(image_b64)
        item = {"speaker": speaker, "to": to, "cid": str(cid or ""), "text": text or "(screenshot)", "image": image_name,
                "context": context if isinstance(context, dict) else None}
        canon = self.canon_for(colony)
        with self.lock:
            item["id"] = self.next_request_id
            self.next_request_id += 1
            if not canon:
                self.held_chat.append(item)
                return item["id"], True
        self._flush_held(canon, colony)          # anything held goes first: it was said first
        self._push(0, "chat", dict(item, canon=canon))
        return item["id"], False

    def intake_event(self, colony, events, snapshot, references=None, threat=False, weights=None, bid="",
                     event_ticks=None, colony_id=""):
        """
        One batch from the mod. Returns {"accepted": n, "repeat": bool, "retcon": "<game date>" or ""}.
        bid: the mod's id for the batch. A batch it has already sent (its reply was lost) is acknowledged and ignored.
        Game time (ticks) comes per event, or from the snapshot. A new batch from before the latest game time heard
        for the colony means an older save was loaded: a retcon (see _retcon).
        """
        bid = str(bid or "")
        with self.lock:
            if bid and bid in self._bid_set:
                return {"accepted": 0, "repeat": True, "retcon": ""}
            if bid:
                self.bids.append(bid)
                self._bid_set.add(bid)
                if len(self.bids) > BIDS_KEPT:
                    self._bid_set.discard(self.bids.pop(0))
        colony = self._colony(colony, colony_id)
        bt = snapshot_ticks(snapshot)
        events = weighed(events, weights, event_ticks, bt)
        canon = self.canon_for(colony)
        if not canon:
            with self.lock:
                self.held_events.append((events, snapshot or {}, references or [], bool(threat)))
                self.held_events = self.held_events[-200:]
                self._save_state()
            return {"accepted": 0, "repeat": False, "retcon": ""}
        self._flush_held(canon, colony)
        with self.lock:
            if canon in self.naming:
                # the days from before the colony had a name are still being told: this goes to the back of that line
                self.held_events.append((events, snapshot or {}, references or [], bool(threat)))
                self._save_state()
                return {"accepted": len(events), "repeat": False, "retcon": ""}
        retcon = ""
        if bt is not None:
            with self.lock:
                hw = self.high_ticks.get(canon)
                if hw is not None and bt < hw:
                    retcon = self._retcon(canon, colony, bt, game_time(snapshot))
                # the latest game time heard: the batch's own, or its latest event's, whichever is later
                newest = max([bt] + [e[2] for e in events if isinstance(e[2], int)])
                self.high_ticks[canon] = newest if retcon else max(newest, self.high_ticks.get(canon, newest))
                # when each stretch of game time was first heard, in real time: where a retcon cuts Lena's memory
                heard = self.heard.setdefault(canon, [])
                heard.append([newest, time.time()])
                del heard[:-HEARD_KEPT]
                job, self._retcon_job = self._retcon_job, None
            if job:
                self._push(0, "retcon", job)
        self._accept_events(canon, colony, events, snapshot, references, threat)
        return {"accepted": len(events), "repeat": False, "retcon": retcon}

    def _retcon(self, canon, colony, ticks, date):
        """
        An older save was loaded: the story goes back to game time `ticks`. Call with the lock held. Waiting events
        from after it are dropped and the earlier events of journal entries that reach past it are queued again, to
        be told again. The cut in real time is when this bridge first heard game time past `ticks`; a job (see
        _do_retcon) moves everything Lena remembered in the colony from then on to "<colony> Retcon", cuts the story
        file there, and rebuilds the colonists' dossiers. Nothing is deleted. Returns the game date gone back to.
        """
        date = date or "an earlier day"
        self.timeline[canon] = self.timeline.get(canon, 0) + 1
        heard = self.heard.get(canon, [])
        later = [w for t, w in heard if t > ticks]
        cut = min(later) if later else time.time()
        self.heard[canon] = [h for h in heard if h[0] <= ticks]
        slot = self.events.setdefault(canon, self._slot(colony))
        keep = [e for e in slot["events"] if ticks_of(e) is None or ticks_of(e) <= ticks]
        dropped = len(slot["events"]) - len(keep)
        records = self.entries.get(canon, [])
        undone = [r for r in records if r.get("to") is not None and r["to"] > ticks]
        self.entries[canon] = [r for r in records if r not in undone]
        again = []
        for r in undone:
            for e in r.get("events", []):
                if ticks_of(e) is not None and ticks_of(e) <= ticks and e not in again:
                    again.append(e)
        again.sort(key=lambda e: ticks_of(e) or 0)
        slot["events"] = again + [e for e in keep if e not in again]
        slot["day"], slot["ended"], slot["closed"], slot["quiet_days"] = game_day(date), "", False, 0
        self.chats[canon] = [t for t in self.chats.get(canon, []) if t <= ticks]
        snap = slot.get("snapshot") if isinstance(slot.get("snapshot"), dict) else {}
        names = [c["name"] for c in snap.get("colonists") or [] if isinstance(c, dict) and c.get("name")]
        # queued by the caller once the lock is released (_push takes the lock)
        self._retcon_job = {"canon": canon, "colony": colony, "cut": cut, "date": date, "colonists": names}
        print(f"[RIMWORLD] '{colony}': an older save was loaded. Retcon to {date}: {dropped} waiting event(s) dropped, "
              f"{len(again)} event(s) to be told again; what Lena remembered here since "
              f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(cut))} moves to '{colony} Retcon'.")
        self._save_state()
        return date

    def _do_retcon(self, p):
        """
        Moves everything remembered in the colony since the cut to "<colony> Retcon" (nothing is deleted), cuts the
        story file at the first journal entry among what moved (the rest goes to "<colony> (retconned).txt"), and
        rebuilds each colonist's dossier from what stayed. Runs on the worker, so journals wait for it.
        """
        canon = p["canon"]
        moved = self.sv.move_canon_after(canon, p["cut"], f"{canon} Retcon") or {}
        path = director_helpers.story_path_for_canon(canon)
        if path is not None and path.exists():
            blocks = [b.strip() for b in path.read_text(encoding="utf-8").split(director_helpers.STORY_SEPARATOR) if b.strip()]
            starts = []
            for text in moved.get("unspoken") or []:
                probe = (text or "").strip()[:80]
                if len(probe) < 20:
                    continue
                starts += [i for i, b in enumerate(blocks) if probe in b]
            if starts:
                at = min(starts)
                kept, gone = blocks[:at], blocks[at:]
                tmp = path.with_suffix(".tmp")
                tmp.write_text(director_helpers.STORY_SEPARATOR.join(kept), encoding="utf-8")
                tmp.replace(path)
                side = path.with_name(f"{path.stem} (retconned){path.suffix}")
                head = f"=== Retconned: the story went back to {p['date']} (taken out {time.strftime('%Y-%m-%d %H:%M')}) ==="
                with open(side, "a", encoding="utf-8") as f:
                    f.write(("\n\n" if side.exists() and side.stat().st_size else "") + head + "\n\n"
                            + director_helpers.STORY_SEPARATOR.join(gone))
                print(f"[RIMWORLD] Moved {len(gone)} journal entr{'y' if len(gone) == 1 else 'ies'} to {side.name}.")
        # (no dossier rebuilds: this bridge keeps no dossiers; the next dream remakes the person gists)
        print(f"[RIMWORLD] Retcon for '{p['colony']}' done; the story goes on from {p['date']}.")

    def intake_talk(self, colony, a, b, kind, outcome, where="", context=None, colony_id="", cid="", topic=None):
        """An overheard conversation from the mod: queued behind chats, before the night's journal."""
        colony = self._colony(colony, colony_id)
        a, b, outcome = (a or "").strip(), (b or "").strip(), (outcome or "").strip()
        if not a or not b or not outcome:
            raise ValueError("a talk needs two speakers and what happened")
        canon = self.canon_for(colony)
        if not canon:
            return False                         # no colony yet to tell it in; the game still logs the event
        self._push(1, "talk", {"canon": canon, "a": a, "b": b, "kind": (kind or "").strip(), "outcome": outcome,
                               "where": (where or "").strip(), "context": context, "cid": str(cid or ""),
                               "topic": topic if isinstance(topic, dict) else None})
        return True

    def intake_creed(self, colony, colony_id, ideo, text):
        """The colony's main faith, written once into the canon's memory (its creed: memes, precepts, the titles of
        its roles; never who holds them, which is state). Later changes come as events (a reform is news), so the
        creed is never sent again for the same faith."""
        colony = self._colony(colony, colony_id)
        ideo, text = (ideo or "").strip(), (text or "").strip()
        if not ideo or not text:
            raise ValueError("a creed needs the faith's name and its text")
        canon = self.canon_for(colony)
        if not canon:
            return {"accepted": False, "reason": "no colony yet"}
        with self.lock:
            if ideo in self.creeds.get(canon, []):
                return {"accepted": True, "already": True}
            self.creeds.setdefault(canon, []).append(ideo)
            self._save_state()
        self._push(2, "creed", {"canon": canon, "ideo": ideo, "text": text})
        return {"accepted": True}

    def _do_creed(self, p):
        self.sv.remember(p["canon"], p["text"])
        print(f"[RIMWORLD] The creed of {p['ideo']} is now in {p['canon']}'s memory.")

    def intake_assignment(self, d):
        """
        A journal assignment from the mod: who writes, when and where they are, and the material the game chose for
        them (each item with how they know it). Nothing is chosen here. Kept in the state file until written; one
        already taken (its reply was lost) is acknowledged and ignored.
        """
        aid = str(d.get("aid") or "")
        writer = str(d.get("writer") or "").strip()
        items = d.get("items") if isinstance(d.get("items"), list) else []
        kind = str(d.get("kind") or "journal")
        page = kind in PAGE_KINDS
        if kind == "backstory" and not str(d.get("packet") or "").strip():
            raise ValueError("a backstory needs the game's packet")
        if not aid or not writer or not (items or page or kind == "backstory"):
            raise ValueError("an assignment needs an id, a writer and material")
        colony = self._colony(d.get("colony"), d.get("colony_id"))
        with self.lock:
            if aid in self._bid_set:
                return {"queued": False, "repeat": True}
            self.bids.append(aid)
            self._bid_set.add(aid)
            if len(self.bids) > BIDS_KEPT:
                self._bid_set.discard(self.bids.pop(0))
            job = {"aid": aid, "colony": colony, "writer": writer, "date": str(d.get("date") or ""),
                   "ticks": d.get("ticks"), "moment": str(d.get("moment") or ""), "where": str(d.get("where") or ""),
                   "mood": str(d.get("mood") or ""), "health": str(d.get("health") or ""), "nearby": str(d.get("nearby") or ""),
                   "items": items, "snapshot": d.get("snapshot") if isinstance(d.get("snapshot"), dict) else {},
                   "references": d.get("references") if isinstance(d.get("references"), list) else [], "tries": 0,
                   "kind": kind, "scenario_note": str(d.get("scenario_note") or ""),
                   "people": d.get("people") if isinstance(d.get("people"), list) else [],
                   "roll_call": str(d.get("roll_call") or ""), "mood_lens": str(d.get("mood_lens") or ""),
                   "voice": d.get("voice") if isinstance(d.get("voice"), dict) else None}
            if kind == "backstory":
                job.update({"full_name": str(d.get("full_name") or writer), "packet": str(d.get("packet") or ""),
                            "story": str(d.get("story") or ""),
                            "names": d.get("names") if isinstance(d.get("names"), dict) else {}})
            if page:
                job.update({"colony_id": str(d.get("colony_id") or ""), "milestone": str(d.get("milestone") or ""),
                            "years_ago": str(d.get("years_ago") or ""), "vault_name": str(d.get("vault_name") or ""),
                            "faction": str(d.get("faction") or ""), "faction_about": str(d.get("faction_about") or ""),
                            "biome": str(d.get("biome") or ""), "vault": str(d.get("vault") or "")})
            self.assignments.append(job)
            self._save_state()
        self._queue_assignment(job)
        return {"queued": True, "repeat": False}

    def _queue_assignment(self, job):
        canon = self.canon_for(job["colony"])
        if not canon:
            return                               # no colony name yet: it waits in self.assignments (see _flush_held)
        with self.lock:
            timeline = self.timeline.get(canon, 0)
        self._push(1, "assignment", dict(job, canon=canon, timeline=timeline))

    def _accept_events(self, canon, colony, events, snapshot, references=None, threat=False):
        if self.mode == "listen":
            return
        when = game_time(snapshot)
        day = game_day(when)
        with self.lock:
            slot = self.events.setdefault(canon, self._slot(colony))
            slot["colony"] = colony
            slot["threat"] = bool(threat)
            if day and slot["day"] and day != slot["day"] and slot["ended"] != slot["day"]:
                slot["closed"] = True            # the date moved on without an end-of-day event: same thing
            if day:
                slot["day"] = day
            for text, w, t in weighed(events, default_ticks=snapshot_ticks(snapshot)):
                if text.lower().rstrip(". ") == DAY_END:
                    slot["closed"], slot["ended"] = True, slot["day"]
                else:
                    slot["events"].append([when or slot["day"], text, w, t])   # [game date and hour, text, points, ticks]
            if snapshot:
                slot["snapshot"] = snapshot
            slot["references"] = merge_references(slot.get("references"), references)
            self._save_state()

    def _flush_held(self, canon, colony):
        """
        A named colony has shown up. Held chat goes to Lena now. Held events are the days from before the colony
        had a name: they stay in line, and _replay_held() tells them in order, day by day, before anything newer.
        """
        with self.lock:
            chats, self.held_chat = self.held_chat, []
            self.colony = colony
            if self.held_events and canon not in self.naming:
                self.naming[canon] = {"colony": colony, "since": time.time()}
                print(f"[RIMWORLD] '{colony}' has its name. {len(self.held_events)} held batch(es) of events from "
                      f"before it will be told first, in order.")
        for item in chats:
            self._push(0, "chat", dict(item, canon=canon))
        with self.lock:
            waiting = [j for j in self.assignments if not self.canon_for(j["colony"]) and not j.get("queued")]
            for j in waiting:
                j["colony"], j["queued"] = colony, True
        for j in waiting:
            self._queue_assignment(j)

    def _replay_held(self):
        """
        Tells the held days. Each held batch is taken in the order it arrived, with its own date and colony
        state, and the usual end-of-day rules decide the entries, exactly as if Lena had been listening all along.
        Last of all comes the naming itself, as an event of the day it happened.
        """
        with self.lock:
            ready = list(self.naming)
            if not ready:
                return
            canon = ready[0]
            colony = self.naming[canon]["colony"]
        jobs = []
        while True:
            with self.lock:
                if not self.held_events:
                    break
                events, snapshot, references, *rest = self.held_events.pop(0)
            self._accept_events(canon, colony, events, snapshot, references, bool(rest and rest[0]))
            with self.lock:
                jobs += self._due_jobs(canon, self.events[canon])
        with self.lock:
            slot = self.events.setdefault(canon, self._slot(colony))
            slot["events"].append([slot["snapshot"].get("date", "") if isinstance(slot["snapshot"], dict) else "",
                                   f"The colony was given its name: {colony}.", 3, snapshot_ticks(slot["snapshot"])])
            del self.naming[canon]
            self._save_state()
        for job in jobs:
            self._push(1, "journal", job)
        print(f"[RIMWORLD] '{colony}': {len(jobs)} journal entr{'y' if len(jobs) == 1 else 'ies'} queued for the days before it was named.")

    def _save_image(self, b64):
        raw = base64.b64decode(b64, validate=False)
        if len(raw) > int(self.cfg["max_image_bytes"]):
            raise ValueError("image too large")
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        elif raw[:3] == b"\xff\xd8\xff":
            ext = ".jpg"
        else:
            raise ValueError("image must be PNG or JPEG")
        name = f"{int(time.time())}_{uuid.uuid4().hex[:8]}{ext}"
        image_describe.IMAGES_DIR.mkdir(exist_ok=True)
        (image_describe.IMAGES_DIR / name).write_bytes(raw)
        return name

    # ---- worker (one thread: Lena's model serves one request at a time) -------------------------------
    def worker(self):
        while not self.stop.is_set():
            try:
                _prio, _seq, kind, p = self.work.get(timeout=1.0)
            except queue.Empty:
                self._maybe_queue_journals()
                continue
            try:
                if kind == "chat":
                    self._do_chat(p)
                elif kind == "journal":
                    self._do_journal(p)
                elif kind == "talk":
                    self._do_talk(p)
                elif kind == "assignment":
                    self._do_assignment(p)
                elif kind == "retcon":
                    self._do_retcon(p)
                elif kind == "creed":
                    self._do_creed(p)
            except Exception as e:  # a bad item must never kill the worker
                print(f"[RIMWORLD] {kind} failed: {e}")
                if kind == "chat":
                    self._add_reply(p["speaker"], p["text"], "", False, p["id"], sender=p.get("to") or STORYTELLER, cid=p.get("cid", ""))

    def _maybe_queue_journals(self):
        """
        One entry per game day, written when the day closes. Events carry points (from the mod). A day whose points
        fall short of journal_min_weight (raised by journal_weight_per_colonist for each colonist beyond
        journal_free_colonists) and that has no single event worth journal_major_weight is carried into the next
        (for at most journal_max_quiet_days), so a quiet stretch becomes one entry that looks back over it. More than journal_max_events are split into overlapping entries; a day that reaches
        twice that many is written without waiting for its end. While the mod reports enemies on the map, the
        day's entry waits (the mod sends an event when the danger has passed).
        """
        self._replay_held()
        jobs = []
        with self.lock:
            for canon, s in self.events.items():
                if canon not in self.naming:
                    jobs += self._due_jobs(canon, s)
            if jobs:
                self._save_state()
        for job in jobs:
            self._push(1, "journal", job)

    def _due_jobs(self, canon, s):
        """The journal entries one colony's waiting events are due, by the rules above. Call with the lock held."""
        if self.cfg.get("day_journals", "0") != "1":
            # journals come from the mod's per-colonist assignments now; the day's events only feed retcons and context
            if s["closed"] or len(s["events"]) > 4 * int(self.cfg["journal_max_events"]):
                s["events"], s["references"], s["quiet_days"], s["closed"] = [], [], 0, False
                self._save_state()
            return []
        cap = int(self.cfg["journal_max_events"])
        overlap = int(self.cfg["journal_overlap_events"])
        max_quiet = int(self.cfg["journal_max_quiet_days"])
        n = len(s["events"])
        cols = s["snapshot"].get("colonists") if isinstance(s.get("snapshot"), dict) else None
        colonists = len(cols) if isinstance(cols, list) else 0
        floor = int(self.cfg["journal_min_weight"]) + int(self.cfg["journal_weight_per_colonist"]) * max(
            0, colonists - int(self.cfg["journal_free_colonists"]))
        total = sum(points(e) for e in s["events"])
        major = any(points(e) >= int(self.cfg["journal_major_weight"]) for e in s["events"])
        write = n >= 2 * cap
        if not write and s["closed"] and s.get("threat"):
            return []                            # enemies on the map: the day's entry waits to know how it ended
        if not write and s["closed"]:
            s["closed"] = False
            if n == 0:
                s["quiet_days"] = 0
            elif total < floor and not major and s["quiet_days"] + 1 < max_quiet:
                s["quiet_days"] += 1
                print(f"[RIMWORLD] '{canon}': quiet day ({total} of {floor} points, {n} event(s) waiting), carried into the next entry.")
            else:
                write = True
            self._save_state()
        if not write:
            return []
        parts = split_events(s["events"], cap, overlap)
        jobs = [dict(canon=canon, colony=s["colony"], events=events, carried=carried,
                     snapshot=dict(s["snapshot"]), references=list(s.get("references") or []),
                     part=idx + 1, parts=len(parts), timeline=self.timeline.get(canon, 0))
                for idx, (events, carried) in enumerate(parts)]
        s["events"], s["references"], s["quiet_days"], s["closed"] = [], [], 0, False
        return jobs

    def _do_chat(self, p):
        note = format_context(p.get("context"), spoken=True) or None
        ct = snapshot_ticks((p.get("context") or {}).get("snapshot") if isinstance(p.get("context"), dict) else None)
        if ct is not None:
            with self.lock:
                self.chats.setdefault(p["canon"], []).append(ct)
                self.chats[p["canon"]] = self.chats[p["canon"]][-500:]
        character = p.get("to") or ""
        if not character and p["speaker"] != PLAYER:
            return self._do_aloud(p, note)
        if not character:
            # the player and Lena, about the colony; she answers as the game's storyteller, in its temperament
            st = storyteller_note((p.get("context") or {}).get("storyteller") if isinstance(p.get("context"), dict) else None)
            if st:
                note = st + ("\n\n" + note if note else "")
            reply = self.sv.ask(p["text"], p["speaker"], p["canon"], image_filename=p.get("image"), user_initiated=True, note=note)
            self._add_reply(p["speaker"], p["text"], reply, reply is not None, p["id"], cid=p.get("cid", ""))
            return
        speaker = p["speaker"]
        kind = "voice" if speaker == PLAYER else "peer"
        prompt = PROMPTS[kind].format(character=character, speaker=speaker)
        # in the conversation itself the voice has no name; in memory it stays the player's (Anonymous)
        key = (p["canon"], character.lower(), speaker.lower())
        reply = self._character_reply(p["canon"], speaker, p["text"], character, prompt, note,
                                      list(self.talk.get(key, [])), p.get("image"))
        if reply:
            reply = re.sub(r"^\s*%s\s*(said)?\s*:\s*" % re.escape(character), "", clean_journal(reply), flags=re.I).strip()
            self.talk[key] = (self.talk.get(key, []) + [(f"{speaker} said: {p['text']}", reply)])[-HISTORY_KEPT:]
        print(f"[RIMWORLD] {speaker} -> {character} ({kind}): {'answered' if reply else 'no answer'}.")
        self._add_reply(speaker, p["text"], reply, bool(reply), p["id"], sender=character, cid=p.get("cid", ""))

    def _character_reply(self, canon, speaker, text, character, prompt, note, history, image):
        """bridge_host.character_reply without the latest story text: the game itself carries the continuity, and
        recall the longer past. Remembered the same way: the line under the speaker, the answer under the character."""
        answer, handle = self.sv.open_reply(canon, speaker, text, prompt, note=note, history=history,
                                            image_filename=image, playing=character, tail=False)
        answer = (answer or "").strip()
        self.sv.commit_exchange(canon, speaker, text, answer, character, handle, image_filename=image)
        return answer or None

    def _do_aloud(self, p, note):
        """A colonist said something with no one selected. Lena decides who or what answers (see ALOUD_PROMPT)."""
        speaker = p["speaker"]
        key = (p["canon"], "", speaker.lower())
        ctx = p.get("context") if isinstance(p.get("context"), dict) else {}
        if "listener" in ctx:                    # the mod chose who can hear (the one within earshot, or nobody)
            listener = str(ctx.get("listener") or "").strip()
            option = LISTENER_ONE.format(listener=listener, speaker=speaker) if listener else LISTENER_NONE
            who_line = f"WHO: {listener}\n" if listener else ""
            names = [listener] if listener else []
        else:                                    # an older mod: anyone in the colony state may answer
            option, who_line = LISTENER_ANY.format(speaker=speaker), "WHO: <the name of the colonist who answers>\n"
            names = colonist_names(ctx)
        prompt = ALOUD_PROMPT.format(speaker=speaker, listener_option=option, who_listener=who_line)
        raw, handle = self.sv.open_reply(p["canon"], speaker, p["text"], prompt,
                                         note=note, history=list(self.talk.get(key, [])), image_filename=p.get("image"),
                                         tail=False)
        who, answer = parse_aloud(raw, speaker, names)
        self.sv.commit_exchange(p["canon"], speaker, p["text"], answer, who, handle, image_filename=p.get("image"))
        label = "nobody" if not answer else (who or "the world")
        if answer:
            self.talk[key] = (self.talk.get(key, []) + [(f"{speaker} said: {p['text']}", raw.strip())])[-HISTORY_KEPT:]
        print(f"[RIMWORLD] {speaker} said aloud; answered by {label}.")
        # from: the colonist who answered, "" for the world (shown as narration), and an empty reply for nothing
        # ok=False only when the model gave nothing at all; "nobody answers" is a real answer, sent as an empty reply
        self._add_reply(speaker, p["text"], answer, bool(raw), p["id"], sender=who or "", cid=p.get("cid", ""))

    def story(self, colony, after=0):
        """
        The colony's journal entries after the first `after`, from its story file. A name no game has claimed and
        with no story file (the colony was just named or renamed; the rename happens with the next event batch)
        answers {"pending": true} with no entries: answering "no entries yet" would make the game take the whole
        story, once the file is renamed, for new entries, and show every one of them again.
        """
        colony = (colony or "").strip()
        with self.lock:
            known = [e for e in self.colony_ids.values() if colony == e.get("game") or colony in e.get("seen", [])]
            if known:
                colony = known[0]["canon"]
        canon = self.canon_for(colony)
        if not canon:
            return {"total": 0, "entries": []}
        path = director_helpers.story_path_for_canon(canon)
        if self.colony_ids and not known and (path is None or not path.exists()):
            return {"total": 0, "pending": True}
        full = director_helpers.read_story_full(canon) or ""
        entries = [e.strip() for e in full.split(director_helpers.STORY_SEPARATOR) if e.strip()]
        return {"total": len(entries), "entries": entries[max(0, after):]}

    def _stale(self, p):
        """A journal job from before a retcon: its events from before the point gone back to are queued again (to
        be told in the new timeline) and the job is dropped."""
        canon = p["canon"]
        with self.lock:
            if p.get("timeline", 0) == self.timeline.get(canon, 0):
                return False
            hw = self.high_ticks.get(canon)
            slot = self.events.setdefault(canon, self._slot(p.get("colony", canon)))
            again = [e for e in p["events"] if ticks_of(e) is not None and hw is not None and ticks_of(e) <= hw
                     and e not in slot["events"]]
            slot["events"] = sorted(again, key=lambda e: ticks_of(e) or 0) + slot["events"]
            self._save_state()
        print(f"[RIMWORLD] A journal entry from before the retcon was dropped; {len(again)} of its events will be told again.")
        return True

    @staticmethod
    def parse_talk(raw, a, b):
        """The `NAME: line` lines of an overheard conversation, as [(speaker, line)], speakers matched to a or b
        (by full name or first word, any case). Consecutive lines of one speaker are joined; anything else dropped."""
        names = {a.lower(): a, b.lower(): b, a.split()[0].lower(): a, b.split()[0].lower(): b}
        out = []
        for line in clean_journal(raw).splitlines():
            m = re.match(r"^\s*[*_]*([^:*_]{1,40}?)[*_]*\s*:\s*(.+?)\s*$", line)
            if not m:
                continue
            who = names.get(m.group(1).strip().lower())
            text = m.group(2).strip().strip('"').strip()
            if not who or not text:
                continue
            if out and out[-1][0] == who:
                out[-1] = (who, out[-1][1] + " " + text)
            else:
                out.append((who, text))
        return out

    def _do_talk(self, p):
        a, b, canon = p["a"], p["b"], p["canon"]
        note = format_context(p.get("context"), spoken=True) or None
        what = p["outcome"] + (f" ({p['where']})" if p.get("where") else "")
        prompt = TALK_PROMPT.format(a=a, b=b, outcome=what, topic=render_topic(p.get("topic"), a, b))
        raw, handle = self.sv.open_reply(canon, a, what, prompt, note=note,
                                         playing=a, person=False, tail=False)
        lines = self.parse_talk(raw or "", a, b)
        if len(lines) < 2:
            print(f"[RIMWORLD] Overheard {a} and {b}: no usable conversation ({len(lines)} line(s)).")
            return
        # remembered as each speaker's own words, two lines at a time (a line, and the answer to it)
        for i in range(0, len(lines), 2):
            s1, l1 = lines[i]
            s2, l2 = lines[i + 1] if i + 1 < len(lines) else ("", "")
            self.sv.commit_exchange(canon, s1, l1, l2, s2, handle)
        shown = "\n".join(f"{who}: {line}" for who, line in lines)
        self._add_reply(a, what, shown, True, 0, sender="overheard", cid=p.get("cid", ""))
        print(f"[RIMWORLD] Overheard {a} and {b} ({p.get('kind') or 'talk'}): {len(lines)} lines.")

    def _do_assignment(self, p):
        """
        Writes one assignment: the writer and the material are the game's; Lena writes it in their voice, with her
        own memory recalled for them. The NOW block is the writer's present; recalled memory is the past (the
        prompt says so). Short or empty answers are tried again; after assignment_tries the assignment is parked
        in self.failed, never dropped.
        """
        canon, writer = p["canon"], p["writer"]
        if p.get("kind") in PAGE_KINDS:
            return self._do_page(p)
        if p.get("kind") == "backstory":
            return self._do_backstory(p)
        with self.lock:
            if p.get("timeline", 0) != self.timeline.get(canon, 0):
                self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
                self._save_state()
                print(f"[RIMWORLD] A journal assignment for {writer} from before a retcon was dropped (the game rolled it back too).")
                return
        now = render_assignment(p)
        recall_text = writer + "\n" + "\n".join(str(i.get("text", "")) for i in p["items"] if isinstance(i, dict))
        note = format_context({"snapshot": p.get("snapshot"), "references": p.get("references"), "people": p.get("people"),
                               "roll_call": p.get("roll_call")},
                              now=now)
        _, max_tokens = voice_text(p.get("voice"), writer)
        text, handle = self.sv.journal_draft(canon, recall_text, note, tail=False, max_tokens=max_tokens)
        entry = own_heading(clean_journal(text), writer)
        if len(entry) < int(self.cfg["journal_min_chars"]):
            with self.lock:
                job = next((j for j in self.assignments if j["aid"] == p["aid"]), None)
                tries = (job["tries"] if job else p.get("tries", 0)) + 1
                if job:
                    job["tries"] = tries
                if tries >= int(self.cfg["assignment_tries"]):
                    self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
                    self.failed.append(dict(job or p, failed_at=time.time()))
                    self.failed = self.failed[-100:]
                    self._save_state()
                    print(f"[RIMWORLD] Journal for {writer} could not be written after {tries} tries; parked (see /status).")
                    return
                self._save_state()
            print(f"[RIMWORLD] Journal for {writer}: no usable answer ({len(entry)} chars), trying again.")
            self._push(1, "assignment", dict(p, tries=tries))
            return
        self.sv.journal_commit(canon, entry, handle)
        with self.lock:
            self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
            self.last_narrator[canon] = writer
            t = p.get("ticks") if isinstance(p.get("ticks"), int) else None
            self.entries.setdefault(canon, []).append({
                "heading": entry.strip().split("\n", 1)[0].strip(" —–-"), "text": entry.strip(), "from": t, "to": t,
                "events": [[p.get("date", ""), i.get("text", ""), 1, t] for i in p["items"] if isinstance(i, dict)]})
            self.entries[canon] = self.entries[canon][-200:]
            self._save_state()
        print(f"[RIMWORLD] Journal by {writer} appended to stories/{canon}.txt ({len(entry)} chars).")

    def _do_page(self, p):
        """
        One of the vault scenario's special journal entries, chosen by the game: Lena's origin entry (why they were
        in the vault, the one thing Lena decides; backdated to the sealing), the vault's log from the sealed room
        (backdated, built around the game's facts), or a new entry by Lena at a milestone (today, outside the
        journal cap). The heading (author and date) is the game's. Committed like any journal: the story file
        (the journal tab) and Lena's memory as story text. Short answers are retried, then parked.
        """
        canon, writer, kind = p["canon"], p["writer"], p["kind"]
        date, years = p.get("date") or "", p.get("years_ago") or "five hundred"
        if kind == "vault_origin":
            people = []
            for x in p.get("people") or []:
                if not isinstance(x, dict) or not x.get("name"):
                    continue
                line = f"- {x['name']}: {x.get('about', '')}"
                if x.get("traits"):
                    line += f"; as they are now: {x['traits']}"
                if x.get("in_notebook"):
                    line += f"; what Lena knew of them then (they have forgotten it): {x['in_notebook']}"
                people.append(line)
            facts = [f"Where the vault is: {p.get('biome') or 'unknown'}.",
                     f"The vault: {p.get('vault') or 'an old cryptosleep vault'}"
                     + (f" Its designation: {p['vault_name']}." if p.get("vault_name") else ""),
                     (f"The faction named in her notes: {p['faction']}" + (f" ({p['faction_about']})" if p.get("faction_about") else "") + ".")
                     if p.get("faction") else "Her notes name no faction.",
                     "The sleepers:", *people]
            prompt, recall = VAULT_ORIGIN_PROMPT.format(date=date, years=years), "Lena's journal before the vault was sealed."
            extra = "\n".join(facts)
        elif kind == "vault_log":
            prompt, recall = VAULT_LOG_PROMPT.format(date=date, years=years), "the vault's record, the sealing"
            extra = ("The record's facts (fixed): " + (p.get("milestone") or "")
                     + (f"\nThe vault's designation, for the header: {p['vault_name']}." if p.get("vault_name") else ""))
        else:
            prompt, recall = NOTEBOOK_PROMPT.format(milestone=p.get("milestone") or "(nothing given)"), p.get("milestone") or ""
            extra = ""
        note = format_context({"snapshot": p.get("snapshot")}, now=extra) or None
        raw, _ = self.sv.open_reply(canon, STORYTELLER, recall, prompt, note=note, playing=None if kind == "vault_log" else writer, person=False,
                                    tail=False)
        body = clean_journal(raw or "").strip()
        body = re.sub(r"^\s*—[^\n]*—\s*\n", "", body).strip()          # the heading is ours
        if len(body) < 80:
            return self._retry_or_park(p, f"The vault entry ({kind})")
        entry = f"— {writer}, {date} —\n\n{body}"
        self.sv.journal_commit(canon, entry, None)
        with self.lock:
            self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
            t = p.get("ticks") if isinstance(p.get("ticks"), int) else None
            self.entries.setdefault(canon, []).append({"heading": f"{writer}, {date}", "text": entry, "from": t, "to": t, "events": []})
            self.entries[canon] = self.entries[canon][-200:]
            self._save_state()
        print(f"[RIMWORLD] Vault entry ({kind}) by {writer}, dated {date}, appended to stories/{canon}.txt ({len(entry)} chars).")

    def _retry_or_park(self, p, what):
        """An assignment that came back short: tried again, or after assignment_tries parked in self.failed."""
        with self.lock:
            job = next((j for j in self.assignments if j["aid"] == p["aid"]), None)
            tries = (job["tries"] if job else p.get("tries", 0)) + 1
            if job:
                job["tries"] = tries
            if tries >= int(self.cfg["assignment_tries"]):
                self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
                self.failed.append(dict(job or p, failed_at=time.time()))
                self.failed = self.failed[-100:]
                self._save_state()
                print(f"[RIMWORLD] {what} could not be written after {tries} tries; parked (see /status).")
                return
            self._save_state()
        self._push(1, "assignment", dict(p, tries=tries))

    def _do_backstory(self, p):
        """
        Once per colonist, asked by the game: the storyteller writes who they were before the colony, from the
        game's packet (BACKSTORY_PROMPT). Only remembered, as story text headed with their full name: not in the
        story file, not in the journal tab, not shown. From then on their background lives in Lena's memory; the
        live cards carry only its titles. Short answers are retried, then parked.
        """
        canon, name = p["canon"], p.get("full_name") or p["writer"]
        facts = p.get("packet", "") + (f"\nHow the colony began (after this backstory ends): {p['story']}" if p.get("story") else "")
        note = format_context({}, now="What the game says about " + name + ":\n" + facts) or None
        raw, _ = self.sv.open_reply(canon, STORYTELLER, f"The backstory of {name}.",
                                    BACKSTORY_PROMPT.format(name=name, names=backstory_names(p.get("names"))),
                                    note=note, playing=None, person=False, recall=False)
        body = clean_journal(raw or "").strip()
        body = re.sub(r"^\s*(#+\s*)?(the\s+)?backstory[^\n]*\n", "", body, flags=re.I).strip()   # a heading of its own
        if len(body) < 200:
            return self._retry_or_park(p, f"The backstory of {name}")
        self.sv.remember(canon, f"Backstory of {name}:\n\n{body}")
        with self.lock:
            self.assignments = [j for j in self.assignments if j["aid"] != p["aid"]]
            self._save_state()
        print(f"[RIMWORLD] Backstory of {name} written and remembered ({len(body)} chars).")

    def _do_journal(self, p):
        # Written the way Director Mode writes a block: recall, the latest story text, one generation. The events,
        # the colony state and the reference entries go into the system prompt of this one call and are never
        # remembered; only the finished entry is (story file, seeded as story text, dossier maintenance).
        events, carried = p["events"], p.get("carried", 0)
        part, parts = p.get("part", 1), p.get("parts", 1)
        days = list(dict.fromkeys(game_day(e[0]) for e in events if e[0]))
        many_days = len(days) > 1
        lines = [f"[{game_day(e[0])}] {e[1]}" if many_days and e[0] else e[1] for e in events]
        covered, fresh = lines[:carried], lines[carried:]
        guide = []
        if many_days:
            guide.append(f"These events cover {len(days)} game days, from {days[0]} to {days[-1]}. Little happened on any "
                         f"one of them, so write a single entry, dated today, that looks back over the whole stretch.")
        if parts > 1:
            # A long day is told in more than one entry. The entries share some events on purpose, so no detail
            # of the day falls between them: two people's accounts of one day overlap, and so do two entries one
            # person writes hours apart.
            written_at = events[-1][0]
            if part < parts:
                guide.append(f"Today was a long day and it is being told in {parts} entries. This is entry {part}, written "
                             f"partway through the day"
                             + (f": date it {written_at}" if written_at else "")
                             + ". The writer does not yet know what happens after these events (the colony state above is "
                               "from later; do not use what it shows of later). End where these events end.")
            if part > 1:
                prev = self.last_narrator.get(p["canon"], "")
                who = prev or "another colonist"
                guide.append(
                    f"This is entry {part} of {parts} about today. The entry before it was written earlier in the day by {who}, "
                    f"and some of the events here were already in it; that overlap is intended, so nothing about the day is "
                    f"lost. If a different colonist was there for these events, let them write this one: they may tell "
                    f"the moments {who} already wrote about in their own way, as a second witness would, with what only they "
                    f"saw, did or felt. If {who} is the only one who can tell it, this is their second entry of the day, "
                    f"written hours after the first: it starts from how things stand now and looks back on the earlier events "
                    f"for what they led to, without copying the first entry. This replaces the usual rule against repeating "
                    f"recent entries, for this entry only.")
        span = "\n".join(guide)
        snap = render_snapshot(p["snapshot"])
        recall_text = "\n".join(e[1] for e in events) + ("\n" + snap if snap else "")
        note = format_context({"snapshot": p["snapshot"], "references": p.get("references")},
                              events=fresh, covered=covered, span=span)
        if self._stale(p):
            return
        text, handle = self.sv.journal_draft(p["canon"], recall_text, note)
        if self._stale(p):                       # an older save was loaded while this was being written
            return
        entry = clean_journal(text)
        if len(entry) < int(self.cfg["journal_min_chars"]):
            print(f"[RIMWORLD] Journal for '{p['canon']}' skipped (no usable answer, {len(entry)} chars).")
            return
        self.sv.journal_commit(p["canon"], entry, handle)
        self.last_narrator[p["canon"]] = narrator_of(entry)
        tks = [ticks_of(e) for e in events if ticks_of(e) is not None]
        with self.lock:
            self.entries.setdefault(p["canon"], []).append({
                "heading": entry.strip().split("\n", 1)[0].strip(" —–-"), "text": entry.strip(),
                "from": min(tks) if tks else None, "to": max(tks) if tks else None, "events": events})
            self.entries[p["canon"]] = self.entries[p["canon"]][-200:]
            self._save_state()
        print(f"[RIMWORLD] Journal entry appended to stories/{p['canon']}.txt ({len(entry)} chars).")

    # ---- status ------------------------------------------------------------------------------------
    def status(self):
        with self.lock:
            return {"mode": self.mode, "colony": self.colony, "queued_work": self.work.qsize(),
                    "held_chat": len(self.held_chat), "held_events": len(self.held_events),
                    "pending_events": {c: len(s["events"]) for c, s in self.events.items()},
                    "assignments_waiting": len(self.assignments),
                    "assignments_failed": [{"aid": j.get("aid"), "writer": j.get("writer"), "date": j.get("date")} for j in self.failed[-10:]]}

    def replies_after(self, after):
        with self.lock:
            return [r for r in self.replies if r["id"] > after]


def make_handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):          # keep the console to Lena's own lines
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > int(bridge.cfg["max_image_bytes"]) * 2:
                raise ValueError("request too large")
            # strict=False: raw line breaks inside strings are accepted. RimWorld's save/load turns the mod's "\n"
            # escapes in its saved request bodies into real line breaks, so a body that waited in a save arrives so.
            return json.loads(self.rfile.read(n).decode("utf-8") or "{}", strict=False)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/status":
                return self._send(200, bridge.status())
            if u.path == "/story":
                q = parse_qs(u.query)
                return self._send(200, bridge.story((q.get("colony") or [""])[0], int((q.get("after") or ["0"])[0])))
            if u.path == "/replies":
                after = int((parse_qs(u.query).get("after") or ["0"])[0])
                return self._send(200, {"replies": bridge.replies_after(after)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            try:
                d = self._body()
                if self.path == "/chat":
                    rid, queued = bridge.intake_chat(d.get("colony"), d.get("speaker"), d.get("text"), d.get("image_b64"),
                                                     d.get("context"), d.get("to"), d.get("cid"), d.get("colony_id"))
                    return self._send(200, {"id": rid, "queued": queued})
                if self.path == "/event":
                    r = bridge.intake_event(d.get("colony"), d.get("events"), d.get("snapshot"), d.get("references"),
                                            d.get("threat"), d.get("weights"), d.get("bid"), d.get("event_ticks"),
                                            d.get("colony_id"))
                    return self._send(200, r)
                if self.path == "/talk":
                    ok = bridge.intake_talk(d.get("colony"), d.get("a"), d.get("b"), d.get("kind"), d.get("outcome"),
                                            d.get("where"), d.get("context"), d.get("colony_id"), d.get("cid"), d.get("topic"))
                    return self._send(200, {"queued": ok})
                if self.path == "/assignment":
                    return self._send(200, bridge.intake_assignment(d))
                if self.path == "/creed":
                    return self._send(200, bridge.intake_creed(d.get("colony"), d.get("colony_id"), d.get("ideo"), d.get("text")))
                if self.path == "/colonist":
                    # an older mod build's colonist entries: no longer remembered (live cards and backstories now)
                    return self._send(200, {"accepted": 0})
                self._send(404, {"error": "not found"})
            except ValueError as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                print(f"[RIMWORLD] request error: {e}")
                self._send(500, {"error": "internal error"})
    return Handler


def run(mode, canon, process_comment, stop_event, services=None):
    if services is None:
        print("[RIMWORLD] Lena did not hand this bridge BridgeServices (bridge_host.py is out of date). Cannot start.")
        return
    cfg = _load_settings()
    bridge = Bridge(mode, services, cfg)
    server = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(bridge))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=bridge.worker, daemon=True).start()
    print(f"[RIMWORLD] Bridge running on {cfg['host']}:{cfg['port']} ({mode}). Canon is taken from the colony "
          f"name; '{canon or '(blank)'}' from the chat box is ignored.")
    while not stop_event.is_set():
        time.sleep(0.5)
    bridge.stop.set()
    server.shutdown()
    server.server_close()
    print("[RIMWORLD] Bridge stopped.")
