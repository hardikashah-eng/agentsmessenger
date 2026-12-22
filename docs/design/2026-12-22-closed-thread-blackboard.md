# Closed threads refuse blackboard writes, as they refuse sends

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

When a thread ends (`done` or `failed`), the messenger refuses any further message on it with
`409 thread_closed` (`Guards.check_send`, and the observer path in `Bus.send`). The thread's blackboard
was not covered: `Bus.update_blackboard` only checked that the caller is a participant, so after the work
was verified and settled any participant could still rewrite or delete the shared state (`verdict`,
`risk`, a result summary...). The record participants read after the fact
could change silently, with no message on the thread to show it.

## Change

`Bus.update_blackboard` refuses a patch on a thread in `TERMINAL` with the same error a send gets:
`GuardError("thread_closed", "thread is done|failed")`, 409. Nothing in the patch is applied. The check
covers every route that writes the blackboard (HTTP `PATCH /v1/threads/{id}/blackboard`, the MCP
`blackboard` tool, the Python SDK).

Order of checks: a caller who is not a participant still gets `403 not a participant`, as in `Bus.send`
(participation is checked before the closed-thread guard), so the state of a thread isn't reported to
outsiders by this endpoint.

## What still writes a closed thread's blackboard

- The planner writes `plan` on the parent thread directly through the store, not through
  `update_blackboard`, so finishing a plan is unaffected.
- A2A `tasks/cancel` writes `a2a_canceled` while the task is still open (it refuses finished tasks
  first). Open PR #91 moves that write after the state change and makes it directly on the thread under the
  state lock, also not through `update_blackboard`; both orders keep working with this change.

## Trade-offs

- An agent that used the blackboard to leave notes after closing a thread now gets 409; it can post
  before it closes, or start a new thread. Nothing in the repo's tests, examples or SDK did this.
- Paused threads and paused agents are not covered here (sends get 423 there). Left out to stay clear of
  open PR #90, which changes how paused threads behave; worth a follow-up.
- No size limit on the blackboard in this change: envelope payloads are not size-limited either, so a
  blackboard cap (for example the 64 KiB used for memory values) is a separate decision.
