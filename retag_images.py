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
retag_images.py: development tool. Re-tags every stored image the way image_tags.py tags a new upload: from what
was said when it was given (the memories seeded with it), never from its description.

    python3 retag_images.py            # dry run: prints old vs new tags for every image, writes nothing
    python3 retag_images.py --apply    # keeps a copy of MEM.db first, then replaces each image's tags

An image the conversation never identified keeps its old tags and is listed at the end, to be tagged by hand.
Needs the model (one or two small calls per image). Run it with Lena stopped.
"""

import shutil
import sqlite3
import sys
import time

import image_tags
from image_tags import DB_PATH


def upload_context(conn, origin_time):
    """(user side, Lena's reply) of the exchange an image was uploaded in: the memories seeded with it."""
    rows = conn.execute("""SELECT COALESCE(s.Name, ''), COALESCE(s.Kind, ''), m.Memory FROM Memory m
                           LEFT JOIN Speakers s ON s.SpeakerID = m.SpeakerID
                           WHERE m.OriginTime BETWEEN ? AND ? AND m.RecallCount >= 0 ORDER BY m.MemRef""",
                        (origin_time - 120, origin_time + 5)).fetchall()
    user = "\n\n".join(f"{name} said: {text}" if name else text for name, kind, text in rows if kind != "self")
    reply = "\n\n".join(text for name, kind, text in rows if kind == "self")
    return user, reply


def main(apply):
    if apply:
        backup = DB_PATH.with_name(f"MEM.db.bak-retag-images-{time.strftime('%Y%m%d-%H%M%S')}")
        src = sqlite3.connect(DB_PATH); dst = sqlite3.connect(backup)
        src.backup(dst); dst.close(); src.close()
        print(f"Backup: {backup}")
    conn = sqlite3.connect(DB_PATH)
    by_hand = []
    for iid, fn, t, desc in conn.execute("SELECT ImageID, Filename, DateCreated, Description FROM Images ORDER BY ImageID").fetchall():
        old = sorted(k for (k,) in conn.execute(
            "SELECT k.Key FROM Nodes n JOIN Keywords k ON k.KeyID = n.KeyID WHERE n.ImageID = ?", (iid,)))
        user, reply = upload_context(conn, t)
        new, needs = image_tags.tag_image(user, reply, saw_image=bool(desc and reply)) if user else ([], True)
        print(f"\nImage {iid} ({fn}): {len(old)} tags -> {len(new)}")
        print(f"  new: {' '.join(new) or '-'}")
        print(f"  old: {' '.join(old)[:300]}")
        if needs:
            by_hand.append((iid, fn))
            print("  -> the conversation never says what this is: old tags kept, tag it by hand")
            continue
        if apply:
            conn.execute("DELETE FROM Nodes WHERE ImageID = ?", (iid,))
            for h in new:
                k = conn.execute("SELECT KeyID FROM Keywords WHERE Key = ?", (h,)).fetchone()
                conn.execute("INSERT INTO Nodes (ImageID, KeyID) VALUES (?, ?)", (iid, k[0]))
            conn.commit()
    conn.close()
    if by_hand:
        print("\nTag by hand (Nodes rows with ImageID set):\n" + "\n".join(f"  ImageID {i}  {f}" for i, f in by_hand))
    print("\nApplied." if apply else "\nDry run: nothing written. Run with --apply to write.")


if __name__ == "__main__":
    main("--apply" in sys.argv)
