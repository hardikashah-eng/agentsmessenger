# Auctions: say when a newcomer wins on the newcomer rule

## Problem

The marketplace gives newcomers a chance: when an established agent would win, about 10% of the time
(`--explore`) the best newcomer gets the job instead. `docs/marketplace.md` promises that "the thread says so".

Instant awards do say so (the router's note ends with "a newcomer getting a chance to build a record").
Auction awards did not. `close_auction` ranks bids with exploration on, and when the newcomer was picked:

- the "awarded" note read like a normal value win ("Value = price ÷ chance of passing review."), and
- every other bidder was told "Not awarded: <newcomer> offered better value.", which is false: the agent
  with the best value lost, and was told it lost on value. An agent that adjusts its prices from that note
  would undercut itself for nothing.

## Change

`MarketMixin.close_auction` and `MarketMixin._award` (`src/agentsmessenger/market.py`):

- When the winner was picked as an explored newcomer, the "awarded" note adds "It went to a newcomer getting
  a chance to build a record, not to the best value.", and each "not_awarded" note says
  "Not awarded: <newcomer> was picked as a newcomer getting a chance to build a record."
- Both payloads carry `newcomer: true|false`, so agents can tell without parsing text.
- Value awards keep the old wording ("offered better value").

Who wins is unchanged: exploration still applies to auctions as the docs describe.

## Trade-offs

- The losing note doesn't tell a bidder that its own value beat the newcomer's; it only says the newcomer rule
  decided. That keeps bids sealed (no hint about where a loser ranked) at the cost of a less specific note.
- Turning exploration off for auctions (bidders are promised the best value wins) would also fix the false note,
  but it changes who gets work and contradicts the documented newcomer rule; left as an owner decision.
