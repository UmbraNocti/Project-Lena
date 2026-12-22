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
lena_state.py: the live, changing state of the running Lena, in one place.

Every other module reads and writes these as attributes of this module (import lena_state; lena_state.x), never
with  from lena_state import x : that would copy the value once and go stale. Nothing here is saved; a restart
starts every value afresh. Each group is added here as the code that owns it moves out of controller.py.
"""

import threading

# True once check_memory_scripts() has found recall.py, seed.py and dream.py and a working database connection.
# False means amnesia mode: nothing is recalled or saved.
memory_scripts_ok = False

# One memory per outage of the language model, not one per unanswered message.
llm_outage_noted = False

# The dream cycle: whether one is running now, the thread running it, and the event that asks it to stop.
dream_running = False
dream_thread = None
dream_stop_event = None

# The idle-to-dream timer (a threading.Timer, restarted on every real turn of conversation); None = not armed.
idle_timer = None

# Bridge calls and memory writes in progress (dream_control.activity). In single-thread mode a dream does not start
# while this is above zero, and they wait while a dream runs. The lock makes "check, then claim" one step on both
# sides.
memory_busy = 0
memory_lock = threading.Lock()

# Short-term context: the last (user, ai) exchange of the direct-chat channel. Bridges are deliberately
# stateless (past conversations come back through recall instead). The lock keeps it safe even with UI locking
# disabled.
short_term = ("", "")
short_term_lock = threading.Lock()

# Post-reply image-gate jobs, by token (see conversation.start_image_job); the page polls /image/result/<token>.
IMAGE_JOBS = {}
IMAGE_JOBS_LOCK = threading.Lock()

# The active bridge, if any (see bridge_host): its platform name, mode (full / listen), canon, loaded module,
# stop event and thread. bridge_active is None when no bridge is running.
bridge_active = None
bridge_mode = None
bridge_canon = None
bridge_module = None
bridge_stop_event = None
bridge_thread = None

# Director Mode (see director_session): idle or editing; the draft being edited; the canon it belongs to; the
# dossier records pulled during this block's generation call (carried to commit time so the maintenance pass can
# review them without re-querying); and a warning for the status line when a turn had to go without recall.
# All reset together by director_session.reset_director_state().
director_state = "idle"
director_draft = None
director_canon = None
director_pulled_dossiers = None
director_memory_warning = None

# An uploaded image whose tags could not be worked out from the conversation (image_tags.py): (filename, canon).
# Lena asked the user what it is; their next direct-chat message in that canon is tagged and linked to it.
pending_image_tags = None

# Dossier rebuilds started by the Director's button, by job id (see director_session.start_dossier_rebuild).
dossier_jobs = {}
dossier_jobs_lock = threading.Lock()
