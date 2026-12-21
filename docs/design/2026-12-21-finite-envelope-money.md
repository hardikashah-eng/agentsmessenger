# Finite envelope costs and budgets

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`EnvelopeIn.cost_usd` and `budget_usd` were `Field(ge=0)`. That refuses negatives and NaN, but not
infinity, and the HTTP API parses bodies with `json.loads`, which accepts the `Infinity` literal. One
message with `"cost_usd": Infinity` (a bug in an agent's cost maths is enough) did this:

- **The thread list stopped loading for everyone.** The thread's spend became infinite and was saved as
  `null` in its JSON, so `Thread` could no longer be read: `GET /v1/observe/threads`, the home page and
  that thread all failed with a 500. The sender also got a 500, although its message was stored.
- **Cost caps refused everyone.** The sender's daily row, the all-agents daily row and its overall spend
  became infinite. Any messenger-wide daily cap set that day then refused every costed send by every
  agent, and an overall cap on the sender refused it forever.
- **An infinite budget became no budget.** `budget_usd: Infinity` was saved as `null`, which the bus
  reads as "no budget", while the stored envelope still said infinity.

## Change

1. `cost_usd` and `budget_usd` on `EnvelopeIn` take `allow_inf_nan=False`, so Infinity is a 422 like
   NaN or a negative. They are the only float fields on `EnvelopeIn` and feed all spend accounting
   (`Thread.budget_usd` and `spent_usd` are only set by the bus from them).
2. A 422 handler (`request_errors.py`) writes non-finite inputs back as strings. FastAPI's default
   handler echoes the input, and its JSON response can't write Infinity or NaN, so these 422s were 500s.
3. `Envelope` (stored messages) reads an old infinite cost as 0 and an infinite budget as null, so
   messages saved before the fix still load.
4. `Store.repair_non_finite_spend()` runs when the store opens. When it finds a thread with a null
   spend, or infinite daily or overall spend, it recounts those from the finite costs of the stored
   messages (an infinite cost counts as nothing). A task breakdown's spend is recounted as its steps'
   spend. On a healthy database it is three `SELECT`s that find nothing (the threads one scans the table once at startup).
5. The plain-words ask box ignores a budget written as hundreds of digits (it parses as infinity),
   instead of passing it to an envelope that now refuses it.

## Trade-offs and assumptions

- An infinite cost is counted as 0 in the repair, not as the cap: there is no real figure to keep.
- The repair assumes a message's spend day is its `created_at` day in the owner's time zone, which is
  how `record_spend` dates it (both use the time of the send).
- A thread whose budget was saved as null from Infinity stays "no budget": it can't be told apart from
  a thread that was meant to have none.
- The server's countersignature on an old message with an infinite cost no longer verifies, since the
  message now reads with a cost of 0. Those messages already failed to serialise (cost written as null).

## Not changed

Agent card hints and rate cards (open PRs #54 and #57) and bids (#43) get the same treatment there.
