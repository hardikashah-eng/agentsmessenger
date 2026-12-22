# The assign box checks cost caps when the owner names an agent

Status: proposed (draft PR) · Date: 2026-12-22 · Follows: 2026-12-21-cost-caps.md, 2026-12-13-plain-ask.md

## Problem

Cost caps promise that a capped agent stops taking work: the router skips it, it can't claim or bid, and
the observer's Assign refuses it with `409 cost_cap_reached`. The assign box ("@coder fix the login bug")
skipped that check. When the owner named an agent, `plain_ask._direct_plan` built the offer by hand and
never asked `can_take_work`, so:

- the preview said "Goes to coder · about $0.02" for an agent at its cap, with no warning;
- Send routed the task to that agent. It couldn't claim it, so the work sat until the agent tried
  (or the pickup timeout), then went to another agent the owner never chose;
- with only the messenger-wide cap reached, claims are refused but nothing reroutes, so the task waited.

## Change

`_direct_plan` now calls `_check_caps(bus, agent, price)` before ranking. When the named agent is at a
cap, or its price is more than it has left, it raises `GuardError("cost_cap_reached", reason, 409)`:

- the preview returns `ok: false` with the plain reason as its summary ("coder reached its daily cost
  cap of $0.05; it takes work again tomorrow, or raise its cap.");
- Send refuses before anything is stored, so no thread is created.

The reason text is `cap_status`'s own, the same words the observer's Assign shows. The second case
("coder's price of $0.02 is more than the $0.01 it has left under its cost cap") is new wording, since
`cap_status` only explains a cap that is fully reached.

## Trade-offs and assumptions

- **409, not 402.** The router answers 402 when every capable agent is capped; the observer's Assign
  answers 409 for one named agent. Naming an agent is the owner's choice, like Assign, so this matches 409.
- **Refuse, don't reroute.** The owner named this agent; silently giving the work to another would
  surprise them. They can raise the cap, or drop the name and let the router pick.
- **Price check uses the standing price** (rate card or cost hint), as the router does. An agent with no
  price is only refused when it is fully capped.

## Not changed

- When no budget is typed, a named agent's price is still not compared with the default thread budget
  ($5.00); the router's own ranking has the same gap. Left for a separate change (see follow-ups in the PR).
