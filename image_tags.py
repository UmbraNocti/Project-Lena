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
image_tags.py: what an uploaded image is, from what the user says about it.

An image is tagged by what it IS (who or what it shows, what kind of image it is), taken from the conversation it
was given in. What it looks like is only a last resort, and even then it can't name anyone: names still come from
the conversation. The model only proposes tags; the code decides, and it can only use handles that already exist in
Keywords or that this exchange's own text brings (its seed creates them a moment later), so the image pipeline never
invents a keyword.

The cascade (tag_image), stopping as soon as TAG_FLOOR handles survive:
  1. the user's message alone (an earlier exchange is about an earlier image)
  2. + Lena's reply, only when a vision model actually saw the image this turn
  3. + the image's description (image_describe.describe_early), only when a vision model saw it: matches what the
     conversation is about to what is visible ("I'm stalking a target through the jungle" + a fox hybrid in a jungle
     -> the speaker). Adds at most SEEN_MAX_STEMS stems, and is enough only if it found a name.
  4. still short: needs_context is True and the caller asks the user (followup_line()); their next message is
     tagged on its own (tag_from_text) and linked to the waiting image (link_tags)
"""

import math
import sqlite3
from pathlib import Path

import llm_client
from keyword_utils import handles_of, known_names

ROOT = Path(__file__).parent.resolve()
DB_PATH = ROOT / "MEM.db"
PROMPT_FILE = ROOT / "prompts" / "image_tag_prompt.txt"
SEEN_PROMPT_FILE = ROOT / "prompts" / "image_tag_seen_prompt.txt"   # stage 3: the conversation + the description

TAG_FLOOR = 3            # fewer surviving handles than this: next stage of the cascade
STEM_MIN_RARITY = 4.0    # a stem (not a name) must be at least this rare to tag an image: drops eye, hair, near, form
MAX_TAGS = 12
MAX_TAG_WORDS = 5        # a "tag" longer than this is a sentence, not a tag, and is dropped
SEEN_MAX_STEMS = 4       # stage 3 stems: a few visible things, never a list of colors and clothes
META = {"imag", "pictur", "photo", "convers", "attach", "upload"}   # words about the act of sharing, never tags

# Blind: no vision model saw the upload, so Lena truly does not know what it shows.
FOLLOWUP_LINE = ("I'm keeping that image, but I'm not sure what I'm looking at. "
                 "What is it, and what should I remember it by?")
# Seen: a vision model saw it, but nothing said who or what it is. Saying "not sure what I'm looking at" here reads
# as "I can't see it", which is false; she can see it, she just has no name to file it under.
FOLLOWUP_LINE_SEEN = ("I'm keeping that image, but nothing here tells me who or what it is. "
                      "What should I remember it by?")


def followup_line(saw_image):
    return FOLLOWUP_LINE_SEEN if saw_image else FOLLOWUP_LINE


def _connection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _rarity(conn, keyid, n):
    df = conn.execute("SELECT COUNT(DISTINCT MemID) FROM Nodes WHERE KeyID = ? AND MemID IS NOT NULL",
                      (keyid,)).fetchone()[0]
    return math.log((n + 1) / (df + 1))     # the same rarity text recall uses (memory_index.TableStore.rarity)


def propose(context_text, description=None):
    """One small, deterministic call: the model's comma-separated tag list, or "" on failure. With a description,
    the stage 3 prompt reads it alongside the conversation."""
    prompt_file = SEEN_PROMPT_FILE if description else PROMPT_FILE
    try:
        prompt = prompt_file.read_text(encoding="utf-8").strip()
    except OSError:
        print(f"[IMAGE_TAGS] {prompt_file.name} missing, no model tags.")
        return ""
    user_text = f"Conversation:\n{context_text}"
    if description:
        user_text += f"\n\nWhat the image shows, from someone who looked at it:\n{description}"
    try:
        return (llm_client.get_completion(system_prompt=prompt, user_text=user_text,
                                          max_tokens=120, temperature=0.0, timeout=60,
                                          preferred_tier="small") or "").strip()
    except Exception as e:
        print(f"[IMAGE_TAGS] Tag call failed: {e}")
        return ""


def fresh_names(text, conn):
    """The names a piece of this exchange brings, the way seeding reads them: a name said for the first time is not
    in Keywords yet when the image is tagged (the exchange is seeded after), but it will be a moment later."""
    return {h for h in handles_of(text or "", known_names(conn)) if h.isupper()}


def filter_tags(raw, conn, fresh=(), max_stems=MAX_TAGS):
    """
    The model's answer -> handles that may tag an image: names first, then stems rarest first. Deterministic:
      - NONE gives nothing; a "tag" over MAX_TAG_WORDS words is a sentence and is dropped (the rest still count)
      - each tag becomes handles the way seeding makes them (keyword_utils.handles_of)
      - a handle survives only if it already exists in Keywords, or is a name in `fresh` (this exchange's own text,
        see fresh_names); meta words never do
      - a stem (lower case) must be at least STEM_MIN_RARITY rare, and at most max_stems of them are kept; names
        (upper case) always survive, and come first, so a run of rare stems can never push a name past MAX_TAGS
    """
    tags = [t.strip() for t in (raw or "").split(",") if t.strip()]
    if not tags or raw.strip().upper().startswith("NONE"):
        return []
    tags = [t for t in tags if len(t.split()) <= MAX_TAG_WORDS]
    in_db = known_names(conn)
    known = lambda name: name in fresh or in_db(name)     # a fresh name opening a tag is still a name, not a stem
    n = conn.execute("SELECT COUNT(*) FROM Memory").fetchone()[0]
    names, stems = [], {}
    for tag in tags:
        for h in handles_of(tag, known):
            if h in META or h in names or h in stems:
                continue
            row = conn.execute("SELECT KeyID FROM Keywords WHERE Key = ?", (h,)).fetchone()
            if h.isupper():
                if row or h in fresh:
                    names.append(h)
            elif row:
                r = _rarity(conn, row[0], n)
                if r >= STEM_MIN_RARITY:
                    stems[h] = r
    return (names + sorted(stems, key=lambda h: -stems[h])[:max_stems])[:MAX_TAGS]


def tag_from_text(context_text, conn=None, description=None):
    """One stage on its own: handles for an image from one piece of conversation (and, for stage 3, the image's
    description). Names the conversation brings count even before it is seeded; the description's never do."""
    own = conn is None
    conn = conn or _connection()
    try:
        if not context_text.strip():
            return []
        return filter_tags(propose(context_text, description), conn, fresh=fresh_names(context_text, conn),
                           max_stems=SEEN_MAX_STEMS if description else MAX_TAGS)
    finally:
        if own:
            conn.close()


def tag_image(user_text, reply_text=None, saw_image=False, image_filename=None):
    """
    The cascade. user_text: the user's message as labeled for the model ("James said: ..."), nothing earlier.
    reply_text: Lena's reply, and image_filename: the upload (for its description); both used only when saw_image
    (a vision model saw the upload this turn).
    Returns (handles, needs_context): needs_context means nothing, not even what the image shows, said what it is.
    """
    conn = _connection()
    try:
        tags = tag_from_text(user_text, conn)
        stage = "user message"
        needs = len(tags) < TAG_FLOOR
        convo = f"{user_text}\n\nI said: {reply_text}" if reply_text else user_text
        if needs and saw_image and reply_text:
            tags = tag_from_text(convo, conn)
            stage = "user message + reply"
            needs = len(tags) < TAG_FLOOR
        if needs and saw_image and image_filename:
            import image_describe
            description = image_describe.describe_early(image_filename, convo)
            if description:
                seen = tag_from_text(convo, conn, description=description)
                tags = (tags + [h for h in seen if h not in tags])[:MAX_TAGS]
                stage = "user message + reply + description"
                # Enough only with a name: what an image looks like can fill in its tags, but not say who it is.
                needs = len(tags) < TAG_FLOOR or not any(h.isupper() for h in tags)
        print(f"[IMAGE_TAGS] {stage}: {tags}" + ("  -> asking the user for context" if needs else ""))
        return tags, needs
    finally:
        conn.close()


def link_tags(filename, handles):
    """Adds handles (from filter_tags: existing keywords, or names the answer itself brings) to an already stored
    image. Returns how many were new links."""
    if not handles:
        return 0
    conn = _connection()
    try:
        row = conn.execute("SELECT ImageID FROM Images WHERE Filename = ? ORDER BY ImageID DESC LIMIT 1",
                           (filename,)).fetchone()
        if not row:
            return 0
        have = {r[0] for r in conn.execute("SELECT KeyID FROM Nodes WHERE ImageID = ?", (row[0],))}
        added = 0
        for h in handles:
            # A name the answer brings may not be seeded yet, and the seed thread may be creating it right now:
            # INSERT OR IGNORE, so both end up with the one row.
            conn.execute("INSERT OR IGNORE INTO Keywords (Key) VALUES (?)", (h,))
            k = conn.execute("SELECT KeyID FROM Keywords WHERE Key = ?", (h,)).fetchone()
            if k and k[0] not in have:
                conn.execute("INSERT INTO Nodes (ImageID, KeyID) VALUES (?, ?)", (row[0], k[0]))
                have.add(k[0]); added += 1
        conn.commit()
        print(f"[IMAGE_TAGS] Linked {added} tag(s) to {filename}: {handles}")
        return added
    finally:
        conn.close()
