# A ceiling on ETA hints

Date: 2026-12-21

## Problem

`AgentCard.eta_hint_s` had a floor (`ge=0`) but no ceiling. When a request is routed, `estimate_fields`
works out the due time as `now + timedelta(seconds=eta)`. Past about 2.5e11 seconds (roughly 7,900 years
from now) that lands after the year 9999 and Python raises `OverflowError`.

`Bus.send` saves the thread and the request before it calls `apply_route`. So one agent with a huge, finite
ETA hint broke every request routed to it:

- The sender got a 500 error. The thread was saved with no assignee and no routing, so nobody got the work.
- A schedule's tick raised before it advanced `next_run_at`. On the next tick the send reused the same
  idempotency key, found the saved request and returned it, so the run was recorded as `sent` even though
  no agent ever got the work.

`_explain` and the award message also call `int()` on the ETA. That raises on infinity, which an
`AgentCard` built in memory can still hold.

## Change

- `models.MAX_ETA_S` is one year (31,536,000 seconds). `models.bounded_eta_s(x)` returns `x` if it is a
  number from 0 to that limit, and `None` (unknown) for anything else: too large, infinite, NaN, negative,
  a bool or not a number.
- `Bus._check_card` calls `MarketMixin.check_eta_hint` when an agent registers or updates its card. A hint
  over the limit gets a 422 with the error code `bad_eta_hint`.
- `estimate_fields` passes the ETA through `bounded_eta_s`. An ETA over the limit, from a card saved before
  this change or from a bid, is stored as `eta_s: null, due_at: null`. That is the same as an agent that
  gave no ETA. The request is still routed.
- `_explain` and the award message use the bounded value. The award message reads the due time from the
  thread's routing, so it can't index a `None` `due_at`.

## Why one year

`pickup_window_s` is already capped at 7 days. An ETA over a year isn't a useful promise for one request:
the router can't plan around it and the overrun check can never fire. A year is still about 8,000 times
below the overflow point, so nothing near the limit comes close to it. `timedelta.max` alone (about 8.6e13 s)
would not be a safe limit, because the `datetime` addition overflows much earlier.

## Trade-offs and assumptions

- The limit is checked in the bus (`_check_card`), not as `le=` on the Field. Records are loaded through
  `AgentRecord`, which inherits the card's validators, so a model-level limit would stop every agent saved
  with a larger hint from loading, and with it the whole directory. Open PR #57 also edits that Field line.
  The downside is that the limit doesn't show up in the OpenAPI schema, and a card built with
  `store.update_card` directly skips it. The readers are hardened for that case.
- A saved card over the limit keeps its value on disk and in `GET /v1/agents`. Only routing treats it as
  unknown. The owner can fix it by updating the card.
- A bid with an ETA over a year is still accepted, as before. The award now records it as unknown rather
  than a due date years away. Rejecting such bids belongs with the bid checks in open PR #43.
- Infinity and NaN hints are also refused by `check_eta_hint` on main. Once #57 lands, Pydantic refuses
  them first. Both give a 422.

## Not changed

- The SDK's `Agent` still bids its card's `eta_hint_s`. With the limit in place, new cards can't hold a
  value large enough to overflow `submit_bid` (#43 covers that path separately).
