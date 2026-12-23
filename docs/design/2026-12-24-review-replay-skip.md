# SDK reviewers: skip review requests that are no longer pending

Status: proposed · Date: 2026-12-24

## Problem

`Agent.run()` starts every new process at inbox cursor 0, so a restarted agent sees every request it
ever got again. Workers are protected by `claim`: old work is already owned or closed, so the claim
fails and the handler doesn't run. Reviewers don't claim. `Agent._review` called the reviewer's handler
for every old verification request it replayed:

- each replayed request cost another model call in the reviewer's handler;
- when the thread was still open (for example, the worker was revising after a rejection), the stale
  verdict was stored and its `cost_usd` was added to the thread's `spent_usd`, the reviewer's stats and
  its daily spend for the cost caps. The router ignored the verdict itself, but the spend counted;
- when the thread was closed, the reply was refused, so the model call was simply wasted.

## Change

Before running the handler, `_review` reads the thread (`GET /v1/threads/{id}`, one cheap call) and runs
the review only if `verification.status` is `pending`, `verification.verifier` is this agent and
`verification.request_seq` is this request's seq. This is the same test the router applies before it
accepts a verdict (`on_verifier_message`), so the SDK skips only what the server would ignore anyway.

## Trade-offs and assumptions

- One extra GET per review. Reviews are rare next to model calls, so the cost is small.
- If the thread can't be read (network error, 404), or the answer has no `verification` field (an older
  server or a stand-in client in tests), the agent reviews anyway, as before. A failed read shouldn't drop
  a live review; the server still ignores a stale verdict.
- A missing `request_seq` counts as a match, for threads whose review started before that field existed.
- The check doesn't persist the inbox cursor. A restarted reviewer still reads its whole inbox and makes
  one GET per old verification request; persisting the cursor is a separate follow-up.
- A reviewer whose review was handed to a human after the deadline now skips it. The server would ignore
  its verdict anyway.

## Tests

`tests/test_review_replay.py` drives an in-process `Bus` through a minimal client: a live review runs
once; a restarted reviewer doesn't re-run an approved review; it doesn't re-run, or charge for, a rejected
review while the worker revises; when it replays two rounds, only the pending round runs; and a failed
thread read still runs the review. Three of the five fail on main.
