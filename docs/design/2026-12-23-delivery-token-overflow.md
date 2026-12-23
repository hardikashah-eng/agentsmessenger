# Delivery records: a token count too large for SQLite no longer blocks a job from finishing

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

When a job is approved (or its owner marks it done with verification off), the market compares the work
with its estimate and writes one row to `deliveries`: wall-clock time, cost, and tokens (`tokens_est` from the
bid or the agent card, `tokens_used` summed over the worker's messages). Token counts come from agents and
have no upper bound in the models, and SQLite stores integers only up to signed 64 bits. A single message with
`tokens_used: 9223372036854775808` (or many large ones whose sum passes the limit) made `sqlite3` raise
`OverflowError` inside `Store.record_delivery`.

That error came after other writes had already been committed (the worker's `approved` stat and its
reputation), so:

- the thread stayed in `claimed` or `verifying` for good: every retry hit the same error (HTTP 500);
- each retry counted the approval again (`approved` went 1, 2, 3, ...), skewing routing.

## Change

`Store.record_delivery` passes each value through `_fits_sqlite`, which turns an integer outside SQLite's range
into `None`. In this table `None` already means "unknown" (tokens not reported), and every reader
(`traits`, `eta_slip`, `check_delivery`) already handles it. The thread's own `routing.actuals` (JSON) still
keeps the reported number, so nothing is hidden from the owner.

## Why the store, not the models

- The sum of many in-range `tokens_used` values can still overflow, so bounding each field alone isn't enough.
- Three sources feed the row (envelopes, bids, cards); the store is the one place they all pass through.
- Bounding the fields in `models.py` would touch lines other open PRs are changing.

## Trade-offs and limits

- An absurd count becomes "unknown" in the delivery history rather than being refused when sent. Refusing
  at send time (e.g. `le=` on `tokens_used`, `tokens_hint` and bid `tokens_est`) is a reasonable follow-up.
- Only this table is covered. Other agent-controlled integers that reach SQLite (an `after` cursor on inbox
  or thread reads) can raise the same error; they are listed as follow-ups.
