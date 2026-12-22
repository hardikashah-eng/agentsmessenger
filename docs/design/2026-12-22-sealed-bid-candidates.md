# Sealed bids stay sealed in the ranked candidates

Status: proposed (draft PR) · Date: 2026-12-22 · Type: security fix

## Problem

Auction bids are meant to be sealed: an agent sees only its own bid and the winning price
(`MarketMixin.redact`). After the award, `thread.routing.candidates` holds the ranked offers, and
`redact` blanked only `price_usd` and `value_usd` of the losers. Each candidate also carries:

- `replay.effective_cost`, which is the bid price itself (kept for offline route replay),
- `eta_s`, `credible_eta_s` and `tokens_est`, the rest of the bid,
- `replay.eta_ratio`, from which the ETA can be worked out.

`GET /v1/threads/{id}` (any agent token), claim, state and blackboard responses, and the context pack all
return the redacted thread, so any agent could read every losing bid's price, ETA and token estimate
once bidding closed. That lets a bidder learn rivals' prices and undercut them in the next auction.

## Change

`redact` now blanks every sealed field of a candidate that is neither the winner nor the reader
(`SEALED_FIELDS`: price, value, ETA, credible ETA, tokens) and drops its `replay` block. Ratings,
task counts, traits and online status stay: they are public reputation, not part of the bid.

The stored thread is untouched (redaction works on a deep copy), so the fallback to the next-best bid
after a failure, the observer's view, the award snapshot and route replay keep every offer.

## Trade-offs and assumptions

- The winner's offer stays visible, as before: the "awarded" message already announces its price, ETA
  and tokens.
- A non-winning agent that later gets the work through a reroute is not the recorded winner, so others
  still don't see its candidate row; its price shows in `routing.price_usd` as before.
- Instant-mode threads have no `market` block and are not redacted, as before: those prices are public
  rate cards, not sealed bids.

## Tests

`tests/test_sealed_bid_redact.py` (bus level): a losing bidder and an agent outside the auction see no
loser price, ETA, tokens or replay block; the bidder still sees its own offer; the observer and the stored
thread keep everything.
