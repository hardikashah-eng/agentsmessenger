# A request cancelled while bidding is open stays cancelled

Status: proposed (draft PR) · Date: 2026-12-22 · Area: work marketplace (sealed-bid auctions), accounting

## Problem

In auction mode a request sits in `open` with `market.status == "open"` while invited agents bid.
The requester (or the A2A `tasks/cancel` call, or the observer) can close the request during that window:
`set_state(..., failed)` moves the thread to `failed`, but nothing touches the auction.

`submit_bid` checked only `market.status`, not the thread's state, and `close_auction` awarded whatever
thread it was given. So once the last invited agent bid, `close_auction` ran on the `failed` thread and
`_award` set it back to `open`, assigned it to the winner and sent the work out. The winner could then claim
it, post a result and finish it, and `settle` charged the requester the agreed price for work they had
cancelled. The same path un-paused a request the observer had paused during bidding.

Reproduced on main: cancel, two bids, winner claims and finishes → thread `done`, requester balance `-0.01`.

## Change

- `submit_bid` refuses a bid on a `done` or `failed` request with `409 thread_closed`, the same code the
  send guards use for a closed thread.
- `close_auction`, before ranking:
  - on a `done` or `failed` request, marks the auction `canceled` (with `closed_at`) and awards nothing;
  - on any other state that is not `open` (paused, or a thread that left `open` some other way), returns
    without awarding and leaves the auction open, so the bidding-window tick closes it once the request is
    `open` again (the tick only looks at `open` threads).

## Trade-offs and assumptions

- The fix sits in the market, not in `set_state`: closing the auction at cancel time would be tidier, but
  `set_state` is touched by many open PRs. As a result a cancelled request whose auction never closes
  (nobody bid, and the tick skips non-open threads) keeps `market.status == "open"` in its data. Nothing acts
  on it any more; the context pack can still say "Bidding open until ..." for it. Follow-up below.
- A bid on a paused request is still accepted and kept sealed; it only cannot trigger an award until the
  request is resumed. Refusing it would throw away bids the observer did not ask to discard.
- `canceled` is a new value of `market.status`. Readers that compare with `"open"` or `"awarded"` are
  unaffected; the reroute path checks `"awarded"` only.

## Tests

`tests/test_closed_auction.py` (bus level): bids after a creator or observer cancel are refused and award
nothing; closing a cancelled auction awards nothing, sends no work and writes no ledger rows; bids on a
paused request wait for it to resume and then award as usual; an ordinary auction still awards.

## Follow-ups

- Close the auction (`canceled`) when a request leaves `open` for a terminal state, so its data and summary
  agree.
- An agent offering the capability can post a `result` into an unclaimed auction thread and take it over
  (handled separately by the open result-takeover PR); with this change such a thread can at least no longer
  be awarded again once it has left `open`.
