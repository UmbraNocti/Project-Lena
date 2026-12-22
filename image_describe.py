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


"""
image_describe.py - Supplemental text descriptions for image memories.

An image is findable only by its tags, which image_tags.py takes from what
the user said about it. When a vision route exists (llm_client.vision_mode()),
this module asks the model to look at the image once and stores a short
description in Images.Description: text the model can reason over when the
image is recalled. It adds no tags itself. When nothing said tells what an
upload is, image_tags.py reads the description early (describe_early) as a
last resort before asking the user; seed then stores that same description. Images without a description work exactly the same, and a blind
setup simply never calls this.

Callers:
  seed.py  - right after an uploaded image is stored (recalled=False)
  image_tags.py - describe_early(), before the reply, only when tagging needs it
  dream.py - Pass 6 backfill for images still lacking a description
             (recalled=True: old images fall under specialist_send_recalled)

A description is only ever stored if the image was really attached to the
call (meta["images_sent"] > 0) — a blind model must never invent one.
"""

import sqlite3
from pathlib import Path

import llm_client

ROOT = Path(__file__).parent.resolve()
DB_PATH = ROOT / "MEM.db"
IMAGES_DIR = ROOT / "images"
DESCRIBE_PROMPT_FILE = ROOT / "prompts" / "image_description_prompt.txt"


def _load(path):
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def _get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


# Descriptions made early, for tagging (image_tags.py stage 3), waiting for seed to store them: one vision call per
# upload, whoever asks first. filename -> description.
_early = {}


def _describe(filename, context_text="", recalled=False):
    """The vision call: a description of one image, or None. Never raises, never stores."""
    if llm_client.vision_mode() is None:
        return None
    path = IMAGES_DIR / filename
    prompt = _load(DESCRIBE_PROMPT_FILE)
    if not path.is_file() or not prompt:
        return None
    # Never spend a call unless the image will really be attached (e.g. the
    # specialist route with specialist_send_recalled = false strips old
    # images, and a blind "description" would just be invented).
    if not llm_client.filter_images([{"path": path, "recalled": recalled}]):
        print(f"[IMAGE_DESCRIBE] {filename} can't be sent on the current vision route, skipping.")
        return None

    user_text = "Describe this image."
    if context_text:
        user_text += f"\n\nConversation it was shared in, for context:\n{context_text}"

    try:
        description, meta = llm_client.get_completion(
            system_prompt=prompt,
            user_text=user_text,
            max_tokens=250,
            temperature=0.2,
            timeout=120,
            images=[{"path": path, "recalled": recalled}],
            return_meta=True,
        )
    except Exception as e:
        print(f"[IMAGE_DESCRIBE] Description call failed for {filename}: {e}")
        return None
    description = (description or "").strip()
    if not description or meta.get("images_sent", 0) < 1:
        print(f"[IMAGE_DESCRIBE] Image not actually seen for {filename}, nothing stored.")
        return None
    return description


def describe_early(filename, context_text=""):
    """
    A just-uploaded image's description, before it is stored: image_tags.py reads it when nothing said tells what
    the image is. Kept for describe_and_link, so the image is still described only once. None when it can't be seen.
    """
    description = _describe(filename, context_text)
    if description:
        _early[filename] = description
    return description


def describe_and_link(image_id, filename, context_text="", recalled=False):
    """
    Generates and stores a description for one image (no tags).
    Returns True only if a description was stored.
    Never raises — every failure just leaves the image as it was.
    """
    description = _early.pop(filename, None) or _describe(filename, context_text, recalled)
    if not description:
        return False

    conn = None
    try:
        conn = _get_connection()
        # The description is text for the model to reason over. It adds no tags: what an image looks like never
        # decides what it is (image_tags.py tags it from what the user said about it).
        conn.execute("UPDATE Images SET Description = ? WHERE ImageID = ?", (description, image_id))
        conn.commit()
        print(f"[IMAGE_DESCRIBE] ImageID={image_id} described.")
        return True
    except Exception as e:
        print(f"[IMAGE_DESCRIBE] DB write failed for ImageID={image_id}: {e}")
        return False
    finally:
        if conn is not None:
            conn.close()


def backfill(limit=10, stop_event=None):
    """Describes existing images that have no description yet. Makes at
    most `limit` description attempts per call (successful or not), taken
    in random order so one image that keeps failing can't starve the rest.
    Returns the number described. Skips images whose file is gone or that
    the current vision route can't send."""
    if llm_client.vision_mode() is None:
        return 0
    conn = _get_connection()
    try:
        rows = conn.execute(
            "SELECT ImageID, Filename FROM Images WHERE Description IS NULL OR Description = '' "
            "ORDER BY RANDOM()"
        ).fetchall()
    finally:
        conn.close()

    done = attempts = 0
    for image_id, filename in rows:
        if attempts >= limit or (stop_event is not None and stop_event.is_set()):
            break
        path = IMAGES_DIR / filename
        if not path.is_file() or not llm_client.filter_images([{"path": path, "recalled": True}]):
            continue
        attempts += 1
        if describe_and_link(image_id, filename, recalled=True):
            done += 1
    return done
