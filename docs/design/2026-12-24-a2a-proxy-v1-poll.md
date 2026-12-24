# A2A proxy: stop polling when a non-streaming remote task settles, in either protocol version

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`A2AProxy.handle` forwards a request to a remote A2A agent that doesn't stream, then polls the task until it
settles. The loop compared the raw `status.state` with the A2A 0.3 names (`completed`, `failed`,
`input-required`, ...). Since the client started speaking A2A 1.0 to peers whose card advertises a 1.0
JSON-RPC interface, those peers answer with `TASK_STATE_COMPLETED`, `TASK_STATE_INPUT_REQUIRED` and so on.
None of them matched, so the proxy:

- polled `GetTask` until `max_wait` ran out (600 s by default) for a task that had already finished, and only
  then posted the result: every request to a 1.0 peer took ten minutes;
- blocked its listen loop the whole time, so every other request routed to that proxy waited too;
- treated `auth-required` (both versions) as a failure: it waited out `max_wait`, posted an error and failed
  the thread, where the streaming path asks the human.

The streaming path already reads states through `a2a_stream.status_name` and stops on `STOP_STATES`.

## Change

- The polling loop reads the state with `status_name` and stops on `STOP_STATES` (final states plus
  `input-required` and `auth-required`), the same set the streaming path uses.
- `auth-required` is answered like `input-required`: an `ask_human` reply, and the thread stays with the
  proxy instead of failing. The default text says the remote needs a sign-in or access.

No API, schema or wire change. 0.3 peers behave as before, except for `auth-required`.

## Tests

`tests/test_a2a_proxy_poll_states.py` drives `A2AProxy.handle` with a recorded fake messenger and an
`httpx.MockTransport` peer (no server needed): 1.0 completed, working-then-completed, input-required and
failed tasks; a 0.3 auth-required task; and a 0.3 completed task (unchanged behaviour).

## Trade-offs and assumptions

- `auth-required` now leaves the thread `working` with an `ask_human` reply rather than `failed`. Assumed
  the owner would rather sign in than resubmit; it matches what the streaming path already does.
- `FINAL_A2A` stays as a module constant though the proxy no longer reads it, in case anything imports it.

## Follow-ups (not in this change)

- A peer may answer `message/send` with a Message instead of a Task. `handle` then fails the thread with
  `A2A proxy error: 'status'`; posting the message's content as the result would be friendlier.
