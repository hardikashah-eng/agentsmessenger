# Notification digests: time the batch from the oldest new item

Status: fix, 2026-12-21. Touches `src/agentsmessenger/notify.py` (`Notifier.run`, the `batching` rule) and
the batching lines of `2026-12-12-waiting-notifications.md`.

## Problem

`Notifier.run` held the digest back while
`min(age of each new item) < batch_s`, that is, until the *newest* new item had waited `batch_s`. The module
docstring promised the opposite ("sent once the oldest new item has waited `batch_s`").

With the newest-item rule, every arrival restarts the wait. If agents raise a new question or result less
than `batch_s` apart (default 60 s; a busy fleet easily does), the digest never goes out: the owner hears
nothing about the first question for as long as the trickle lasts. A bus-level run with a fake clock and one
new question every 40 s showed `batching` at 0, 40, 80 ... 280 s with 8 items waiting and nothing sent.

## Decision

Batch on the oldest new item: `batching` while `max(age of each new item) < batch_s`. So:

- the first new item waits at most `batch_s` (plus one ticker interval) before a digest goes;
- everything that arrives in that window rides along in the same digest (bursts still become one message);
- items that arrive after a digest wait their own `batch_s` for the next one, which `max_per_hour` and quiet
  hours still limit as before.

The regression test `test_a_steady_trickle_cannot_hold_the_digest_back` adds a question every 40 s and
expects digests at 80 s (3 items) and 200 s (3 items). It fails on the old rule. The existing batching test
encoded the newest-item rule ("the second item is still fresh"), so it now checks that a second item 30 s
into the window is sent with the first once the first has waited 60 s.

## Trade-offs

- A burst that straddles the `batch_s` mark becomes two digests instead of one. That is the price of a
  bounded delay; `max_per_hour` (default 6) still caps the count.
- Considered: keep the debounce (wait for `batch_s` of quiet) but cap the wait at a multiple of `batch_s`.
  It sends fewer messages during long trickles but adds a second knob and still contradicts the documented
  rule; the oldest-item rule is simpler and is what the docstring and settings already describe.
- Reminders were never held by batching and are unchanged.
