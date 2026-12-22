# Paused threads stay paused until the owner resumes them

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

A thread is paused by the human owner (`POST /v1/observe/threads/{id}/pause`) or by the loop guard when agents
repeat themselves. While it is paused, agents' sends are refused with `423 thread_paused`.

But `POST /v1/threads/{id}/state` let the thread's owner or creator move it out of `paused` on its own:
to `working` (straight back to work), to `open` (back to the pool, the owner cleared), or to `failed`,
which for the owner reroutes the work to the next capable agent. So the agent that was looping could lift
the loop guard's pause with one call and carry on sending, and the owner's own pause could be undone by
the agents it was meant to stop.

A paused agent had the same gap: its sends, claims and bids are refused (`423 agent_paused`), but it could
still close, fail or release threads it held.

## Change

In `Bus.set_state`, for agent callers only (the observer path, `agent=None`, is unchanged):

- A paused agent can't change any thread's state: `423 agent_paused`, as for its sends.
- On a paused thread, an agent can't change the state: `423 thread_paused`, as for sends. The one exception
  is the asker (the thread's creator, when it isn't also the owner) moving it to `failed`. That is how an
  A2A client cancels its task (`tasks/cancel`), and it ends the work instead of restarting it: the creator
  isn't the owner, so no reroute runs.

The human owner still resumes (`/resume`) or closes the thread themselves.

## Trade-offs and assumptions

- An owner agent that wants to give up on a paused thread now has to wait for the owner to resume it.
  Failing it would reroute the work, which is a way out of the pause.
- The SDK's agent loop (`agent.py`) already catches the error from `set_state` and moves on.
- A2A cancel of a paused task still works; a paused asker can't cancel (its sends are refused too).
- `update_blackboard` and hand-off were left as they are; hand-off already refuses a paused thread.

## Tests

`tests/test_paused_thread_state.py`, at the bus level: owner and creator can't lift a pause, the looping
agent can't resume the loop guard's pause, the asker can still withdraw, the owner can still resume and close,
and a paused agent can't change states until resumed. Seven of its nine cases fail on main.
