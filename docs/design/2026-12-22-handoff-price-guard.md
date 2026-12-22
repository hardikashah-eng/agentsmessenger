# Handoff to a named agent: its price must fit the budget and its caps

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

When the router picks an agent, it skips anyone whose price is more than what's left of the requester's
budget (`rank_workers(..., budget)`) or more than the agent has left under its cost caps
(`_offers` → `can_take_work(agent, price)`). An agent handing its work to a **named** agent
(`POST /v1/threads/{id}/handoff` with `to`, the `hand_off` MCP tool, `Client.handoff(..., to=...)`)
skipped both price checks: `hand_off` called `can_take_work(target)` with no price, and never looked at the
budget. So a coder on a $1 task could pass it to a $3 agent, and an agent with $1 left under its daily cap
could be handed $3 work, both of which the router itself would never do.

## Change

`HandoffMixin.hand_off` works out the named agent's price the way `reroute(..., to_agent=...)` will record
it (`_handoff_price`: same capability choice, then `rate_for`), and refuses the handoff before anything moves:

- `409 cost_cap_reached` when the price is more than the agent has left under its cost caps;
- `422 over_budget` when the price is more than `budget_usd - spent_usd` (the code and status the
  marketplace already uses for an over-budget bid). The message names both amounts and suggests another
  agent or letting the router pick.

A thread with no budget, or an agent with no known price, is unaffected. A handoff with no `to` is the
router's pick and is not changed here (the budget for that branch is in a separate change).

## Trade-offs and assumptions

- **Refuse, not escalate.** The handing-off agent still owns the work and can choose again, so a refusal
  keeps the thread where it was and asks nothing of the owner. Asking the owner to approve the overspend
  would be a larger feature (a sign-off card); refusing matches how the market treats an over-budget bid.
- **Price is the standing price** (rate card, then cost hint), the same figure the router records as
  `routing.price_usd`. An agent may in the end spend less or more; the per-message budget guard still
  stops actual spend past the budget.
- `_matching_cap` is imported from `router.py` so the capability (and so the rate card entry) matches
  what `reroute` uses; a copy could drift.

## Tests

`tests/test_handoff_price.py`, at the bus level: over-budget refused, already-spent counted, the default
thread budget applies when the request names none, a rate card beats the cost hint, no budget accepts any
price, and a price above what the agent has left under its cap is refused. Five of the six fail on main.
