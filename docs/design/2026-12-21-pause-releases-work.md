# Pausing an agent hands its unclaimed work on at once

Date: 2026-12-21

## Problem

When the observer pauses an agent (`POST /v1/observe/agents/{agent}/pause`, the home page's Pause
button, `Bus.human_pause_agent`), work the router had already assigned to that agent but that it had
not claimed stayed assigned to it. A paused agent can't claim, so the work sat until the router's tick
found the pickup window had run out. The tick then:

- added a timeout to the paused agent's stats,
- recorded a failure against its reputation for that kind of work,
- and only then rerouted, with the reason "<name> did not pick it up within 90s".

So pausing an agent cost the requester the full pickup window (longer for agents with their own
`pickup_window_s`), and it marked the agent as unreliable for something it was told not to do.

## Change

`human_pause_agent` now calls the existing `release_assigned_work` when an agent goes from running to
paused. That is the same step the cost caps use when an agent reaches its cap: each open thread
assigned to the agent, unclaimed, with a routed request and no open auction, goes to the next agent
now, with the reason "<name> was paused". The paused agent is already left out of ranking, so the
next agent is someone else. With nobody left, the thread goes to the human now, as the reroute does
whenever no other agent can take the work.

Left as before:

- Work the agent has claimed stays with it; the observer can still reassign or pause that thread.
- Pausing an agent that is already paused, and resuming one, move nothing.
- With the router turned off, pausing only pauses.
- Open auctions are left to the market, which already ignores paused bidders.

## Trade-offs

- Pausing is now an action with a side effect on threads: a short pause followed by resume does not
  give the agent its unclaimed work back. The alternative, holding work for a paused agent, is what
  produced the timeouts and failures, and an observer who wants it back can assign it again.
- When no other agent can take the work, the owner is asked straight away instead of after the
  pickup window. That is a message sooner, but it is the same message they would have had later.
- `release_assigned_work` lives in the cost caps mixin and its docstring talks about caps; it is
  reused here rather than moved, to keep this change out of the caps file that other open changes edit.

## Tests

`tests/test_pause_releases_work.py`, at the bus level: the move and the absent timeout and failure,
claimed work staying put, escalation with nobody else, pausing twice and resuming, and the router off.
