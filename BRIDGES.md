# Bridges

How things outside Lena talk to her, for whoever writes the next one (us included). Read it with
`bridge_host.py` open. See `CODEMAP.md` for where everything else lives.

There are three ways in. Pick the simplest one that does the job.

## 1. `process_comment` bridges: Lena's interface to the outside world (preferred)

Discord, email, Reddit, RSS, a dropped file. The bridge knows its platform; Lena's controller knows everything
about memory. That split is the point: a `process_comment` bridge cannot cause a memory error, because it never
touches memory.

**Contract.** The script lives in the Lena folder, is named in `settings.txt` (`bridge_<name> = <script>.py`), and has

```python
def run(mode, canon, process_comment, stop_event):
    ...
    reply = process_comment(text, speaker)   # str, or None when Lena does not reply
```

- `mode` is `full` (Lena may reply) or `listen` (she only remembers). `canon` is the story/partition everything is
  remembered in, or empty for open memory.
- The bridge hands over **what was said and by whom**. `speaker` is the person (or, for the file bridge, the
  document's name) and becomes their identity in memory, so use something stable.
- The controller does the rest: canon gating, the reply gate (should she answer at all), recall, generation,
  seeding, dossiers (`bridge_host.process_bridge_comment` -> `conversation.run_conversational_pipeline`).
- Keep your own bookkeeping (what was already handled, rate limits, lockouts) in your own files, **not** in
  MEM.db. See the dedupe files the existing bridges keep.
- Loop until `stop_event` is set; sleep in short slices so `!quit` is quick.
- `process_comment` can take a long time (generation, and see the concurrency rule below). Do not hold a network
  session open across it unless you can reconnect afterwards (the email bridge reconnects to mark a message read).

## 2. `BridgeServices` bridges: Lena inside another system (trusted, mostly local)

For when Lena is part of something bigger that has its own state, like the RimWorld mod (`rimworld_bridge.py`).
These get everything a `process_comment` bridge gets plus `services`, a `BridgeServices`, if their `run()` has a
`services` parameter. Use this kind only when `process_comment` really cannot do the job: every method here
writes to memory in some specific way, and with that comes the responsibility to use it right.

| Method | What it does | Writes |
|---|---|---|
| `ask(text, speaker, canon, user_initiated, reply, note)` | One message through the normal pipeline, with the reply gate forced open (`reply=True`) or shut (`reply=False`: only remembered, e.g. a colonist's entry). `note` is live context for this call only. | the message (and reply) |
| `character_reply(..., person=True)` | Lena answers *as a character*; the answer is remembered as that character's words. | both lines |
| `open_reply(..., person=True)` / `commit_exchange(...)` | Generate first, decide afterwards who the answer belongs to (or parse a whole conversation, as the RimWorld bridge's overheard talks do), then remember it. Pass `person=False` for automated work nobody is waiting on: it then waits out a dream instead of waking Lena. | at commit |
| `journal_draft(canon, recall_text, note)` / `journal_commit(canon, text, handle)` | A Director-style story block: drafted with nothing remembered, then committed to the story file and memory (seeded only; see below). | at commit |

Lena's side of these methods is `close_bridge.py`: a variant of the conversational pipeline (as Director Mode is), built from the pipeline's own stages, with Director recall, the bridge's prompt as persona, the game's `note` as NOW and recall plus story text labelled MEMORY. `ask()` is the plain pipeline, with its recall labelled MEMORY too.
| `move_canon_after`, `rename_canon`, `rebuild_dossier` | Canon housekeeping (retcons, naming) and the dossier button's rebuild. | moves / gists |
| `person_waiting()` | Optional. Call it when a person's message arrives, before queueing it, so a dream is stopped for them (single-thread mode) instead of after it. | nothing |

Rules for these bridges:

- **Raw data never goes into memory.** Game events, logs, live state go in `note` (this call's system prompt only)
  and come out as something Lena wrote (a journal entry), which is what she remembers.
- **Never delete.** Move rows to another canon instead (`move_canon_after`).
- **No dossiers.** Game memories (journals, chats, overheard talks, entries) are only *seeded*; `commit_exchange` and
  `journal_commit` run no dossier pass. The system being integrated already holds the state, and the dream's person
  gists (Pass 7) sum people up. A per-commit dossier pass was tried and credited a journal narrator's knowledge to
  everyone the entry named. Director Mode, Lena's own story tool, keeps its dossier pass.
- **Reuse the pipelines.** If a new need can be met by an existing method, use it; if it really needs a new one,
  keep it small and put it here, in `BridgeServices`, so the contract below applies to it.
- **Test any database change on a copy** of MEM.db (SQLite backup API), and point recall at the copy too: recall
  bumps `RecallCount` on what it returns.

## 3. Lena's own Flask UI

Not a bridge. `controller.py` + `ui.html` is her personal front door: short-term context with the user, Director
Mode, the dossier button, `!dream`. A person typing here always comes first.

## The concurrency contract

Some setups can run one model call at a time; some can run many. `settings.txt: lock_ui_during_processing`
says which:

- **`true` (single-thread, the default).** While Lena dreams, every bridge call that would reach the model or
  memory **waits**, and resumes exactly where it was when the dream ends. Nothing is dropped; the bridge just sits
  in a holding pattern (`[BRIDGE:<name>] Holding until Lena finishes dreaming.` / `... resuming.`). A person
  typing (the UI, a game chat, `ask(user_initiated=True)`, `person_waiting()`) **stops** the dream instead.
  And a dream does not *start* while a bridge call or a memory write is in progress: the idle timer looks again
  60 seconds later.
- **`false` (concurrent).** Nothing waits. Bridges, writes and dreams run side by side.

**This is enforced by the controller, not by bridges.** `dream_control.activity(person=...)` wraps
`process_bridge_comment`, every `BridgeServices` method that reaches the model or memory, and every background
memory write (`memory_gateway`'s seed threads). A bridge needs **no dream code of its own**; if it adds a new way
into memory, that way must go through `BridgeServices` (and so through `activity`), never around it.

**Why writes during a dream are safe either way.** Each dream cycle is recorded in the `DreamRuns` table (when it
started, when it finished, or `0` if it was stopped, and how many of its 7 passes completed). "When did she last
dream" is the *start* of the last cycle that finished Pass 1, so anything written while a dream ran is newer than
that and is consolidated by the next one. Gists never depended on this: each gist folds in everything since its
own date.

## Writing a new bridge: checklist

1. Can it be a `process_comment` bridge? Then it should be.
2. `run(mode, canon, process_comment, stop_event)`; loop until `stop_event`; short sleeps.
3. Choose `speaker` names that stay the same for the same person.
4. Own bookkeeping in your own files, never in MEM.db.
5. Assume `process_comment` may take minutes; reconnect anything that can time out.
6. Only if it truly integrates Lena into another system: take `services`, keep raw data in `note`, never delete,
   call `person_waiting()` when a person's message arrives if your worker may be held.
7. No dream handling of your own: the controller does it.
8. Add it to `settings.txt` (`bridge_<name> = <script>.py`) and to the table in `CODEMAP.md`.
