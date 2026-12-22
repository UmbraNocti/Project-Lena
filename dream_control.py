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
dream_control.py: running the dream cycle and deciding when to run it.

Moved out of controller.py unchanged. dream.py is loaded fresh from disk on every call (importlib). Whether a
dream is running, its thread, its stop event and the idle timer live in lena_state. The chat route calls
request_stop_dream_and_wait() before it answers, so a dream never competes with a conversation (unless the
coprocessing setting says it may), and reset_idle_timer() on every real turn. Bridges get the same rule, and the
single-thread hold, from bridge_host._bridge_call (see BRIDGES.md).
"""

import importlib.util
import threading
import time
from contextlib import contextmanager

import lena_state
from lena_config import ROOT, SETTINGS, coprocessing_enabled

BRIDGE_BUSY_RETRY_SECONDS = 60      # a bridge is mid-task when the idle timer fires: look again this much later


def run_dream():
    """
    Async, fire-and-forget dream cycle.

    Owns a fresh threading.Event for this run and hands it to dream.run()
    as stop_event. Each call reloads dream.py as a brand-new module via
    importlib (see below), so the event can't live as module-level state
    inside dream.py itself — it has to be created and held here, and
    passed in explicitly, or a controller-side stop request would have no
    way to reach whichever dream_mod instance is actually running.
    dream_thread is likewise kept here so request_stop_dream_and_wait()
    below has something to join() on.
    """
    if not lena_state.memory_scripts_ok:
        lena_state.dream_running = False                 # release a claim made by _idle_timer_fired
        return
    lena_state.dream_stop_event = threading.Event()
    # Claimed before the thread starts, not inside it: a bridge call checking dream_running in between must see it.
    lena_state.dream_running = True
    def _run(stop_event):
        try:
            try:
                import memory_gateway                     # here, not at the top: memory_gateway imports this module
                memory_gateway.prune_move_records()       # move revert records past their 60 days
            except Exception as e:
                print(f"[WARNING] Move records not pruned: {e}")
            spec = importlib.util.spec_from_file_location("dream", ROOT / "dream.py")
            dream_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(dream_mod)
            if hasattr(dream_mod, "run"):
                print("[DREAM] Running manual dream cycle...")
                dream_mod.run(stop_event=stop_event)
                print("[DREAM] Dream cycle complete.")
        except Exception as e:
            print(f"[WARNING] dream.py error: {e}")
        finally:
            lena_state.dream_running = False
    lena_state.dream_thread = threading.Thread(target=_run, args=(lena_state.dream_stop_event,), daemon=True)
    lena_state.dream_thread.start()


def request_stop_dream_and_wait():
    """
    Cooperative stop, called from the chat route instead of the old
    soft-lock bail-out message. Signals the running dream cycle to finish
    whatever LLM call + DB write it's currently mid-item on and exit at
    the next pass boundary (see dream.py's "Cooperative interruption"
    docstring section), then blocks on dream_thread.join() until it
    actually has. No polling on either side — join() is the
    synchronization point, and its return is the confirmation.

    Cost is bounded by one LLM call + one DB write (typically a few
    seconds, worst case something like a minute), not by how much of the
    cycle was left to run. A no-op if no dream cycle is currently active.
    """
    if not lena_state.dream_running or lena_state.dream_stop_event is None:
        return
    print("[DREAM] Stop requested — waiting for dream cycle to reach a safe exit point.")
    lena_state.dream_stop_event.set()
    if lena_state.dream_thread is not None:
        lena_state.dream_thread.join()
    print("[DREAM] Dream cycle stopped — proceeding with pending command.")


def run_dream_sync():
    """Blocking dream cycle — used on shutdown."""
    if not lena_state.memory_scripts_ok:
        return
    lena_state.dream_running = True
    try:
        spec = importlib.util.spec_from_file_location("dream", ROOT / "dream.py")
        dream_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dream_mod)
        if hasattr(dream_mod, "run"):
            print("[SHUTDOWN] Running dream cycle before shutdown...")
            dream_mod.run()
            print("[SHUTDOWN] Dream cycle complete.")
    except Exception as e:
        print(f"[WARNING] dream.py error during shutdown: {e}")
    finally:
        lena_state.dream_running = False


def check_idle_dream_conditions():
    """
    Loads dream.py and asks it whether an automatic dream cycle is warranted
    right now. All DB-side judgment (time-since-last-pass, memory-count-
    since-last-pass) lives in dream.py, matching how recall.py/seed.py own
    their own queries. Fails closed (no dream) on any error.
    """
    if not lena_state.memory_scripts_ok:
        return False
    try:
        spec = importlib.util.spec_from_file_location("dream", ROOT / "dream.py")
        dream_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dream_mod)
        if not hasattr(dream_mod, "should_run_dream"):
            return False
        min_interval = int(SETTINGS["dream_min_interval_seconds"])
        min_new_memories = int(SETTINGS["dream_min_new_memories"])
        return bool(dream_mod.should_run_dream(min_interval, min_new_memories))
    except Exception as e:
        print(f"[IDLE-DREAM] should_run_dream() check failed, skipping: {e}")
        return False


def reset_idle_timer():
    """
    (Re)starts the idle-to-dream timer. No polling loop — a single
    threading.Timer that gets cancelled and restarted on genuine UI
    activity (chat() calls this on every real turn). If it's ever allowed
    to run out uninterrupted, _idle_timer_fired() below checks whether a
    dream cycle is warranted, then reschedules itself either way — this
    keeps the check going during long idle stretches (e.g. background
    bridge activity slowly satisfying the memory-count gate) without ever
    needing a tight polling loop.
    """
    if lena_state.idle_timer is not None:
        lena_state.idle_timer.cancel()
    try:
        idle_seconds = int(SETTINGS["idle_dream_check_seconds"])
    except (KeyError, ValueError):
        idle_seconds = 300
    if idle_seconds <= 0:                    # 0 or less: no automatic dreaming ("!dream" still runs one)
        lena_state.idle_timer = None
        return
    lena_state.idle_timer = threading.Timer(idle_seconds, _idle_timer_fired)
    lena_state.idle_timer.daemon = True
    lena_state.idle_timer.start()


def _idle_timer_fired():
    """
    Fires only when the idle window has elapsed with zero resets — i.e.
    the user hasn't typed anything (directly) in that whole window. Only an
    already-running dream cycle blocks re-firing.

    In single-thread mode (the default; see coprocessing_enabled) a dream
    does not start in the middle of a bridge's work: if a bridge call is in
    progress (or a memory write), look again in BRIDGE_BUSY_RETRY_SECONDS
    instead of waiting a whole idle window. The dream is claimed under
    memory_lock, so no bridge call can begin between the check and the dream. In concurrent mode the
    dream starts as it always has, and bridges carry on alongside it.
    """
    if lena_state.dream_running or not check_idle_dream_conditions():
        reset_idle_timer()
        return
    if not coprocessing_enabled():
        with lena_state.memory_lock:
            if lena_state.memory_busy > 0:
                print(f"[IDLE-DREAM] A bridge or a memory write is mid-task; trying again in {BRIDGE_BUSY_RETRY_SECONDS} s.")
                retry = threading.Timer(BRIDGE_BUSY_RETRY_SECONDS, _idle_timer_fired)
                retry.daemon = True
                lena_state.idle_timer = retry            # a real turn of conversation cancels it like any idle timer
                retry.start()
                return
            lena_state.dream_running = True              # claimed: bridge calls from here on hold
    print("[IDLE-DREAM] Conditions met — triggering automatic dream cycle.")
    run_dream()
    reset_idle_timer()


@contextmanager
def activity(person=False, label=None):
    """
    The concurrency contract (BRIDGES.md), in one place so no bridge has to remember it. Every bridge call that can
    reach the model or Lena's memory runs inside this (bridge_host), and so does every background memory write
    (memory_gateway's seed threads), whoever started it.

    person=True: someone is typing to Lena right now (a game chat, a user-initiated ask). It resets the idle timer
    and, in single-thread mode, stops a running dream, exactly as the direct chat does.
    person=False: everything else (an email, a feed item, a journal, a colonist entry, a canon move, the seeding
    that follows any of them). In single-thread mode it waits while Lena dreams and resumes where it was when she
    is done; nothing is lost.

    In concurrent mode (lock_ui_during_processing = false) nothing waits: bridges, writes and dreams run side by
    side, and DreamRuns keeps the consolidation straight (dream.get_temporal_watermark). Either way the work is
    counted in lena_state.memory_busy, so a single-thread dream does not start in the middle of it.
    """
    if person:
        reset_idle_timer()
    held = False
    while True:
        if not coprocessing_enabled() and lena_state.dream_running:
            if person:
                request_stop_dream_and_wait()
            else:
                if not held and label:
                    print(f"[{label}] Holding until Lena finishes dreaming.")
                held = True
                while lena_state.dream_running:
                    time.sleep(2)
        with lena_state.memory_lock:                     # a dream is claimed under the same lock
            if coprocessing_enabled() or not lena_state.dream_running:
                lena_state.memory_busy += 1
                break
    if held and label:
        print(f"[{label}] Lena is awake; resuming.")
    try:
        yield
    finally:
        with lena_state.memory_lock:
            lena_state.memory_busy -= 1
