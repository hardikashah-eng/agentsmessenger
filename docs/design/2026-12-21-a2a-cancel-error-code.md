# A2A tasks/cancel on a finished task answers -32002

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

An A2A client that calls `tasks/cancel` on a task that has already finished (completed, failed or
already canceled) gets a generic server error, `-32000`, with `data.code = "not_cancelable"`.
A2A 0.3.0 gives this case its own code: `TaskNotCancelableError`, `-32002`
(https://a2a-protocol.org/v0.3.0/specification/, section 8.2, "An attempt was made to cancel a task
that is not in a cancelable state (e.g., it has already reached a terminal state...)").

`a2a.py` already defined `TASK_NOT_CANCELABLE = -32002`, but nothing used it: `_tasks_cancel` raises
`GuardError("not_cancelable")` and the JSON-RPC handler mapped every `GuardError` to `-32000`.
Clients written against the spec (the A2A SDK types include a `TaskNotCancelableError` for
`-32002`) see an unknown server error and may retry or report a failure for what is
really "nothing to cancel".

## Change

- A small table, `GUARD_RPC_CODES`, maps guard codes that the spec names to their A2A code. Today it
  has one entry: `not_cancelable` → `-32002`.
- `guard_error_code(e)` looks the code up and falls back to `-32000` (server error), so every other
  guard refusal (rate limits, cost caps, closed or paused threads) answers exactly as before.
- The handler's `except GuardError` branch uses it. The message and `data.code` are unchanged.

## Other codes checked

- `NotFound` already maps to `-32001` (`TaskNotFoundError`), including a task the caller is not a
  participant in. That is right for `tasks/get` and `tasks/cancel`.
- `Forbidden` (a participant who is not the task's creator tries to cancel) stays `-32000`. The spec
  has no dedicated code for it.
- An unknown method answers `-32601`, as JSON-RPC requires. `-32004` (`UnsupportedOperationError`) is
  for a known operation the agent doesn't support; the streaming PR (#32) uses it for that.

## Trade-offs and assumptions

- A table rather than a special case in the handler, so later spec codes (for example `-32005` for
  content types) are one line. The cost is one module-level name.
- The error message stays "task already finished" rather than the spec's typical "Task cannot be
  canceled"; the spec calls the message string typical, not required, and the code is what clients
  match on.
- Kept to one hunk in the handler and new lines elsewhere, so it merges cleanly with the open PRs
  that edit `a2a.py` (#29 `A2AProxy.handle`, #32 card, `mount_a2a` and method dispatch).

## Tests

`tests/test_a2a_cancel_errors.py`: canceling twice raises `not_cancelable` and maps to `-32002`;
other guard codes stay `-32000`; and, through the HTTP handler, `tasks/cancel` on a completed task
answers `-32002` and leaves the task `completed`.
