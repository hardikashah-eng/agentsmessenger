# A request deadline without a timezone is read as UTC

Status: proposed · Date: 2026-12-22

## Problem

`EnvelopeIn.deadline` accepts any ISO time, including one with no offset ("2026-12-23T17:00:00").
The thread created for the request kept that naive value. In auction mode, `submit_bid` compares
`utcnow() + eta` (timezone-aware) with `thread.deadline`; Python refuses to compare aware and naive
times, so every bid with an ETA on such a request raised `TypeError` (a 500 over HTTP). The auction
then closed with no bids and fell back to rate cards, so the requester's deadline did nothing.

## Fix

`Thread.deadline` gets a field validator: a naive deadline is given UTC, an aware one is kept as is.
The bus already keeps every time in UTC (`utcnow()`), and plain-language asks already produce aware
deadlines, so UTC is the only reading consistent with the rest of the system.

Because the validator sits on the `Thread` model, it covers both new threads (`store.create_thread`)
and threads already stored with a naive deadline (they are re-validated on every read).

## Not changed

- The envelope itself (`EnvelopeIn` / `Envelope`) is untouched, so what clients sign and what the
  server countersigns is byte-for-byte the same.
- `market.submit_bid` is untouched (another open PR edits those lines).

## Trade-offs and assumptions

- A client that meant local time but sent no offset now gets UTC. Rejecting naive deadlines with a 422
  would be stricter, but it would refuse requests that work today in instant mode and would change
  what the envelope accepts; reading them as UTC is the smaller change.
- The thread's `deadline` now serialises with `+00:00` when the request sent a naive time.
