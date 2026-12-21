# Reassigning: the observer can't give work to a paused agent

Status: proposed (draft PR) · Date: 2026-12-21 · Kind: bug fix

## Problem

`Router.assign` (the observer's "give this thread to that agent", `POST /v1/observe/threads/{id}/assign`)
checked that the agent exists and is under its cost caps, but not that it is paused. A paused agent can't
claim (`claim` answers `423 agent_paused`), so the reassigned work sat with it until the pickup timeout
(90 seconds by default, longer for agents with their own pickup window), then counted a timeout and a
failure against an agent that was only paused, and moved on.

`hand_off` to a named agent already refuses a paused target with `409 agent_paused`, and the router and
the assign box (`plain_ask`) already skip paused agents. Only the observer's direct reassign let one through.

## Change

`assign` refuses a paused agent with the same error `hand_off` gives: `GuardError("agent_paused",
"<name> is paused", 409)`. The check sits after the "no such agent" check and before the cost-cap check,
the same order `hand_off` uses. Nothing on the thread changes when it is refused.

## Trade-offs and assumptions

- **409, not 423.** `423` is what a paused agent gets for its own action (claim, bid, send). Here the
  observer is the caller and the conflict is with the target's state, so it matches `hand_off`'s 409.
- **Refuse rather than queue.** An alternative was to accept the assignment and hold it until the agent is
  resumed. That would need a new waiting state and timeout rules; refusing is consistent with `hand_off`
  and tells the observer at once. They can resume the agent and assign again.
- Assigning to the thread's creator is still allowed for the observer (unlike `hand_off`); not changed here.

## Tests

`tests/test_assign_paused.py` (bus level, no HTTP): assigning to a paused agent is refused with
`agent_paused`/409 and the thread is untouched; once the agent is resumed the assignment goes through and
the agent can claim. The first test fails on main.
