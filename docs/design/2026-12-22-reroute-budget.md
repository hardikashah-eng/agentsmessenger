# Rerouted work stays inside the requester's budget

Status: proposed (draft PR) · Date: 2026-12-22 · Kind: bug fix (accounting)

## Problem

A request's first route leaves out every agent whose price is more than the request's budget
(`plan_route` passes `budget_usd` to `rank_workers`). When the work moves on, `RouterMixin.reroute`
ranks the remaining agents again, but with no budget at all. So:

1. A user asks for `code.task` work with `budget_usd=0.05`. `cheap` ($0.02) gets it; `pricey` ($0.50) is
   left out because it doesn't fit.
2. `cheap` fails, doesn't pick the work up in time, or hands it off to "whoever the router picks".
3. `reroute` gives it to `pricey` at $0.50. When the result is approved, `settle` pays the agreed $0.50
   from the requester: ten times the budget they set, to an agent the router had just ruled out.

Reproduced on `main` with the bus alone (no HTTP): the thread's `price_usd` becomes 0.5 and the
requester's ledger balance ends at -0.5 on a $0.05 request.

The same happens with the default $5.00 thread budget, and with a budget partly spent: if the first
agent spent $0.06 of $0.10 before failing, the next agent may cost $0.05, though only $0.04 is left.

## Fix

`reroute` passes what is left of the thread's budget (`budget_usd - spent_usd`, or none when the thread
has no budget) to `rank_workers`, the same rule `close_auction` and `submit_bid` already use. Agents with
no price are still eligible, as on the first route. With nobody left who fits:

- after a failure the thread fails, as it does today when nobody is left;
- after a missed pickup or a handoff to the router, the owner is asked to assign it or close it.

This covers every reroute that picks the next agent itself: the claim timeout in `tick`, a failure in
`set_state`, an agent's handoff without a named target, and work released at a cost cap.

## Not changed

- **The observer's own reassign** (`assign`) and **a handoff to a named agent** still pick that agent:
  the owner or the agent made the choice. A follow-up could warn, or refuse a named handoff to an agent
  priced over the budget left.
- **The next-best bidder after an auction** (`market.status == "awarded"`) is left as it is; open PR #62
  changes that line. The bids were already ranked against the budget when the auction closed; once #62
  lands, its `_bidder_can_take` check is the place to also compare the bid with the budget left.
- **The first route** with no budget on the request still ranks without one (the thread then gets the
  default budget), so a first route can pick an agent the default budget would refuse on reroute.

## Trade-offs

- A thread whose first agent spent most of the budget may now go to the owner instead of a pricier agent.
  That is the point of a budget; the owner can raise it or assign someone.
- The remaining budget, not the full one, is the limit, because the requester already paid for what the
  first agent spent. This matches auctions.

## Tests

`tests/test_reroute_budget.py` (bus level): failure and missed-pickup reroutes skip an agent over budget,
the spent part of the budget counts, and a reroute that fits still moves and pays the agreed price.
