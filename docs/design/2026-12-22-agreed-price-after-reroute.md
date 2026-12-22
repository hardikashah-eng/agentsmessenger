# Agreed price follows the worker that will be paid

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`costs.agreed_price` read the auction's award first (`market.award.price_usd`) and only fell back to
`routing.price_usd` when the award had no `price_usd` key at all. Two things went wrong:

- **Stale price after a reroute.** When the auction winner fails, times out, hands off or is reassigned
  by the observer, the router gives the work to the next-best bidder (or the named agent) and records
  that agent's price in `routing.price_usd`. The award keeps the first winner's price. The cost view
  kept showing the first winner's price ("Agreed price $0.01", `agreed_price_usd: 0.01`) while
  `settle` paid the new worker's price on approval (`paid_usd: 0.03`).
- **`None` hides the real price.** An award made from rate cards when nobody bid can carry
  `price_usd: None` (the winner has no rate card or cost hint). The key exists, so the fallback never
  ran, and after the work moved to a priced agent the task showed no agreed price at all.

`docs/marketplace.md` says the agreed price is what is debited on approval, so the number shown should be
the one `settle` uses.

## Change

`agreed_price` reads `routing.price_usd` (the current worker's price, set on award, reroute, hand-off and
reassignment, and the value `settle` pays). It uses the award only for a thread whose routing has no
price recorded, which keeps older stored threads readable.

## Tests

`tests/test_agreed_price_after_reroute.py`, at bus level:

- an auction winner fails, the next-best bidder gets the work: the label and `agreed_price_usd` show the
  new price, and after approval `agreed_price_usd == paid_usd`;
- a rate-card award with no price, then the observer reassigns to a priced agent: the new price shows.

Both fail on main.

## Trade-offs and assumptions

- The award stays as an auction record (who won first, at what price); only the cost view changes.
  The thread summary line "Awarded to X at $p" still describes the award, which is accurate history.
- When the current worker has no price (`routing.price_usd` is `None`), the agreed price is `None`
  even if the original award had one, because nothing will be paid. That matches `settle`.
