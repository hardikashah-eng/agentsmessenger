# Bid validation: one bad sealed bid can't stall auctions or the router

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`submit_bid` checked a wall-clock `eta_at` ("must be in the future") but not a duration `eta_s`, and it
checked `price_usd < 0` but not NaN or infinity. So an invited agent could bid `eta_s: -600`, `NaN` or a
huge number, through the HTTP API (`BidBody.eta_s` is an unconstrained float) or the bus directly.

A negative ETA breaks the award. `rank_workers` divides each credible ETA by the median one and raises the
ratio to a fractional power (`eta_ratio ** T[strategy]`). With one negative and one positive ETA the ratio
is negative, Python returns a complex number, and `round(value, 6)` raises `TypeError`. Then:

- `close_auction` fails, so the auction stays `open` forever and the request is never awarded;
- `tick_market` raises on every tick, and because it runs first in the router's `tick`, claim timeouts,
  review timeouts and every other auction's close stop for the whole messenger;
- if the bad bid was the last one, the bid call itself fails with a 500.

Infinite or very large `eta_s` raised `OverflowError` (a 500) on `now + timedelta(...)`. A NaN price passed
every check and made the ranking order meaningless.

## Goal

A bid with an unusable ETA or price is refused with `422 bad_bid`, and the ranking can't be crashed by a
bad ETA that is already stored.

## Design

1. `submit_bid` refuses `eta_s` that is negative or not finite, `price_usd` that is not finite, and an
   `eta_s` so large that the due time overflows. All are `422 bad_bid`, like the existing `eta_at` checks.
   The due time is computed once and reused for the deadline check and the stored `eta_at`.
2. `rank_workers` uses an ETA only when it is a finite number above zero (`usable_eta`). Anything else
   counts as "no ETA given", which already has a defined (slightly worse) score. This covers bids stored
   before the fix and keeps live awards and decision replay on the same formula.

The checks live in `market.py`, so every path to a bid (HTTP, MCP, Python) gets them.

## Alternatives

- `Field(ge=0, allow_inf_nan=False)` on `BidBody` in `server.py`: catches HTTP only, not bus or in-process
  callers, and `server.py` is edited by many open PRs. Worth adding later as a second layer.
- Clamping negative ETAs to zero: hides a broken client and still lets it look "fastest".

## Testing

`tests/test_bid_validation.py` (bus level, no HTTP): negative, NaN, infinite and overflowing `eta_s` and
non-finite prices are refused; normal bids and `eta_s: 0` still work; an auction holding a stored negative
ETA closes on the next tick and awards the bidder with a real ETA. On `main`, 8 of the 9 cases fail.

## Risks, trade-offs and assumptions

- Assumes `eta_s: 0` keeps its current meaning (accepted, treated as "no estimate"), matching the
  `eta_hint_s >= 0` rule on agent cards. Refusing 0 would match `eta_at`, but could break existing clients.
- A client that sent negative or non-finite values now gets a 422 instead of a silent accept.
- A winner whose stored bid has a negative ETA still gets a due time in the past and reads as late. Rare,
  and only for bids saved before this fix.

## Follow-ups

- Constrain `BidBody` (`eta_s >= 0`, `price_usd >= 0`, finite) so OpenAPI shows the rules.
- `confidence` is stored unchecked; it isn't used in ranking today, but should be limited to 0..1 if it is.
