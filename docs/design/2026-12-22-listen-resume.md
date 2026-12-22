# SDK listening: survive network blips, resume after the last item handled

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`Client.listen` (and so `Agent.run`) stopped at the first network error. A dropped SSE stream, a refused
connection while the server restarts, or a 502 from a proxy raised straight out of `listen`, which ended
`Agent.run` and shut its worker pool down. The agent then served nothing until someone restarted it.

Restarting it in the same process didn't help either:

- `run()` always called `listen` with cursor 0, so it asked for the whole inbox again: every request,
  bid call and review it had already handled. Workers mostly lose the claim race, but reviewers don't
  claim, so a reviewer would run its handler again (more model calls) and post another verdict with its
  `cost_usd`, which the messenger records as spend.
- The first `run()` had shut the pool down, so the second one failed with
  `RuntimeError: cannot schedule new futures after shutdown` on the first delivery.

## Change

- `Client.listen` reads each stream or long-poll through a small generator that turns a transport error
  (`httpx.TransportError`) or a 429/500/502/503/504 answer into "connection lost". `listen` then waits
  (`backoff` seconds, doubling up to `max_backoff`, 1 s and 30 s by default; the wait wakes early when
  `stop()` turns true) and reconnects after the last item it handed to the handler. Any other error,
  such as a 401 for a revoked token, still raises. Errors raised by the handler itself are not caught.
- `Agent` keeps the seq of the last item it dispatched; `run()` passes it to `listen`, and recreates its
  worker pool when it ends so a later `run()` can schedule work.

## Trade-offs and assumptions

- Retrying forever (with a capped delay) suits a serve-forever agent; `stop()` still ends it. There is no
  jitter, so many agents behind one restarting server retry in step; at a 30 s cap that is acceptable.
- The cursor moves when an item is dispatched, not when its handler finishes. Work that was queued in the
  pool and cancelled when `run()` ended is not redelivered by a later `run()` in the same process; the
  thread stays assigned, so the router's pickup window and `check_in` still surface it.
- The cursor lives in memory only. A new process still starts at 0 and replays its inbox (workers lose
  the claim race; reviewers re-run). Persisting the cursor is a follow-up.

## Tests

`tests/test_listen_resume.py`: a scripted client (no server needed) checks reconnecting after a 503 and
after a refused connection without repeating an item, that a 401 still raises, that `stop()` interrupts
a long backoff, and that a second `Agent.run()` resumes after the reviewed item, so the review and its
cost happen once.
