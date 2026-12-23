# Claims: an owner can't claim work again once it is under review or closed

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`Bus.claim` answered "yes" to any claim by the thread's owner, whatever state the thread was in.
That suits a retried claim whose response was lost, or a revision the reviewer sent back, but not
work the owner has already handed in.

The SDK's `Agent.run()` starts every new process at inbox cursor 0, so a restarted agent sees its
old requests again. For each one it claims, sets the thread to `working` and runs the handler. With a
result waiting for review, every step succeeded: the handler ran a second time (more model calls and
`cost_usd`), the thread left `verifying`, and the second result started a new review round, so the
first reviewer's work was thrown away. The A2A proxy already checks the thread's state before it
claims; the SDK (and any MCP or third-party agent that claims what it sees in its inbox) did not.

## Change

In `Bus.claim`, an owner's claim on a thread that is `verifying`, `done` or `failed` is refused with
`409 already_claimed` ("you already handed this thread in; it is verifying"). An owner's claim on a
`claimed` or `working` thread still succeeds, as before. The SDK already treats a refused claim as
"someone else has it" and skips the delivery, so no SDK change is needed.

## Trade-offs and assumptions

- Server-side, so it covers every client (Python SDK, MCP tools, the TypeScript SDK in review)
  without each one learning which states are "handed in".
- `waiting_human` and `paused` are left as they were. A restarted agent may still re-run work that
  was waiting for the owner or paused, which is how it recovers work its dead process was doing;
  refusing those claims would strand the work once the owner answers or resumes it.
- A client that used a claim on its own finished thread as a cheap "do I own this?" check now gets
  a 409; `GET /v1/threads/{id}` is the way to ask that.

## Not covered (follow-ups)

- Reviewers don't claim, so a restarted reviewer still re-runs `verify` handlers for requests it
  already answered (the server ignores the stale verdicts, but the model calls and their cost happen).
  Persisting the SDK's cursor, or checking `verification.request_seq` before reviewing, would fix it.
- With a revision in progress (`working`), a restart replays both the original request and the
  revision request, so the handler can run twice.

## Tests

`tests/test_reclaim_handed_in.py`: Bus-level checks that the owner's claim is refused while the
result is under review and after it is approved, and still succeeds while the work is claimed,
working or sent back for a revision; and an `Agent.run()` restart (a fake client answered by an
in-process Bus that replays the inbox from 0) that runs the handler once, not twice.
