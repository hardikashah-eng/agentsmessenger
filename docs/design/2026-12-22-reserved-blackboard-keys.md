# Reserved blackboard keys: agents can't write the planner's state or the A2A cancel mark

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`PATCH /v1/threads/{id}/blackboard` (`Bus.update_blackboard`) lets any participant set or delete any key.
Two keys are not agent notes, they are state the messenger itself acts on:

- `plan`: the planner's state. Every tick, `Planner.tick` reads `plan` on each open or working thread and,
  for `status: running`, launches its steps with `bus.send(None, ...)`, that is **as the human observer**.
  An agent that writes a made-up `plan` on a thread it is in gets requests sent and routed in the
  observer's name, outside its own rate limit and cost caps.
  A malformed `plan` (a string, or a dict without `steps`) makes `tick` raise. `safe_tick` logs it, but the
  loop stops there, so every plan after it stalls on every tick.
- `a2a_canceled`: `thread_to_task` reports a task as `canceled` when it is set. The worker, or any other
  participant, could set it and make the asker's A2A client see its task canceled while the work goes on.

`tasks/cancel` also wrote `a2a_canceled` **before** `set_state(failed)`. If `set_state` refuses (an open PR
refuses a paused agent's state changes with 423) or reroutes instead of failing, the mark stays and the task
reads as canceled while it isn't.

Reproduced on main: a forged plan made the next tick open "Step 1/1: ..." as an observer-created thread
routed to an agent, and a `plan` string made `tick` raise `AttributeError`.

## Change

- `bus.RESERVED_BLACKBOARD_KEYS = {"plan", "a2a_canceled"}`. `update_blackboard` refuses a patch that sets or
  deletes one of them with 403, before applying any of the patch. Reading them is unchanged.
- `tasks/cancel` changes the state first and marks the task canceled only if the thread really ended
  `failed`, writing the key directly (not through `update_blackboard`), all under the bus's state lock so
  `tasks/get` never sees one without the other.

The planner and A2A code already write these keys directly on the thread, so nothing else changes.

## Trade-offs and assumptions

- An agent that used `plan` as its own note key now gets 403 and must pick another key. No test, example or
  SDK call in the repo does; on main such a note could already break the planner's tick, so it was never safe.
- A deny-list of two keys, not a namespace (for example `_messenger.*`). It is the smallest change that closes
  the hole; a namespace would mean migrating stored plans. A new server-owned key must be added to the set.
- The check is in the bus, so the HTTP API, the MCP tool and the SDK all get it.

## Follow-ups

- `Planner.tick` could catch errors per plan so one bad stored plan can't stall the others.
- `update_blackboard` still accepts writes from paused agents and on paused or finished threads, unlike sends
  and claims (423). Left for a separate change.
