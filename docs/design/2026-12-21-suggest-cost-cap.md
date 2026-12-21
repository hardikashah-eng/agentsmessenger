# Workload: don't suggest moving work to an agent at its cost cap

Status: proposed (draft PR) · Date: 2026-12-21 · Area: workload view (`/v1/observe/workload`)

## Problem

The workload view suggests moving a task that waits on a stuck or overloaded agent to a free agent
that can do the same kind of work. The owner presses Move, which calls the observer assign endpoint.

`Workload._suggest` checked that the candidate was online, not paused, not the creator, not already
tried and not busy, but not its cost caps. `RouterMixin.assign` refuses an agent at a cap with
`cost_cap_reached`. So the view could suggest a move that Move always refuses, and it could hide a
better suggestion: the capped agent took the slot as the least-loaded candidate.

Reproduction on main: a stuck `a-coder`, a free `b-coder` whose daily cap is $0.00. The view
suggests `a-coder -> b-coder`; `assign(tid, "b-coder")` then raises `cost_cap_reached`.

## Change

`_suggest` skips a candidate unless `bus.can_take_work(agent, agent.cost_hint_usd, now)` is true.
The answer is worked out once per agent per summary, since a cap check reads the store.

## Trade-offs and assumptions

- Uses the agent's usual price (`cost_hint_usd`), as reviewer selection in the router does. `assign`
  checks only whether the agent is at a cap, so an agent with some money left but less than its usual
  price is no longer suggested even though Move would accept it. That agent would likely be refused
  when it sends its result, so not suggesting it is the safer reading.
- With the messenger-wide daily cap reached, every agent is capped and no move is suggested, which
  matches what assign does.
- The agent rows don't yet say "at its cost cap"; that's a separate, visible change.

## Tests

`tests/test_workload.py::test_an_agent_at_its_cost_cap_is_not_suggested` (bus level): no suggestion to
a capped agent or one whose price is over what it has left; raising the cap brings the suggestion back
and Move succeeds. It fails on main.
