# A2A status updates: a resumed task posts its state again

Status: proposed (draft PR) · Date: 2026-12-24 · Module: `src/agentsmessenger/a2a_stream.py`

## Problem

`Timeline._ingest_status` posted each remote status as a `task_status` inform whose idempotency key was
`(seq, task_id, "task_status", state)`. The key holds only the state name, so a state is posted at most once
per request. A task that goes working → auth-required → working (the user authorized out of band) or
working → input-required → working shows the owner "auth-required" as its last update and never says that
the task resumed. The second "working" is dropped as a duplicate, both by the in-process `_sent` set and by
the server's idempotency check.

The key is meant to dedup replays: the reconnect snapshot, polled `GetTask` lookups and the resubscribe echo
all repeat the state already seen, and a restarted handler must not repost what the journal already has.
Those must stay deduped. A different state in between is not a replay; it is a new update.

## Change

- A status equal to the state the timeline last saw is a replay and posts nothing (as before).
- A state reached again after a different one counts as a new visit. The first visit keeps the bare state as
  its key (`"working"`), so keys already in the journal and restarted handlers still dedup on it. Later
  visits use `"working#2"`, `"working#3"`, …, which are deterministic for the same history.
- Terminal states (completed, failed, canceled, rejected) never resume. After one has been seen, a later
  non-terminal state is the task store lagging the stream, so it keeps the bare key and dedups exactly as
  before (`test_stream_terminal_is_provisional_until_lookup_agrees` keeps its behavior).

## Trade-offs and assumptions

- Visits are counted in process. A handler restarted mid-task sees only the current snapshot and starts
  counting at 1, so a state it re-reaches after the restart that was already posted once before it (for
  example a second input-required) dedups against the earlier post. That is the same as today; the fix
  covers the live stream and the reconcile loop, which is where resumes happen.
- A peer that genuinely flaps between two states gets one post per flip. Each is a real transition the
  owner asked to see; replays of one state still post once.
- The status timestamp was not used in the key: it is optional in A2A and some peers restamp lookups.

## Tests

`tests/test_a2a_status_resume.py` drives `Timeline` and `A2AProxy._reconcile_stream` with a fake messenger
that drops repeated keys like the server does. Resume after input-required and after out-of-band auth fail
on main and pass here; replays, polls, a lagging store and a restarted handler still post once.
