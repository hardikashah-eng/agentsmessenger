# Tickers see every live thread, not only the 500 idle longest

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`Store.threads_in_states` returned at most 500 threads, oldest `updated_at` first. Every background ticker
reads its work through it:

- `RouterMixin.tick`: claim timeouts and reviewer timeouts (`open`, `verifying`);
- `MarketMixin.tick_market`: closing sealed-bid auctions (`open`);
- `Planner.tick`: starting plan steps and merging plans (`working`, `open`);
- `Notifier.waiting`: "waiting on you" digests (`waiting_human`, `verifying`).

Threads that sit still keep the oldest `updated_at`, and they don't move. Open requests that no agent can
take, or results waiting for the owner's approval, are exactly that kind. Once 500 of them build up, they
fill the whole list on every tick, and every newer thread is cut off for good: an agent that never claims
its work keeps it forever, an auction never closes, a plan never moves on, and the owner is never told.
Nothing fails or logs; the work just stops.

## Fix

`threads_in_states` returns every matching thread by default (`limit=None`). A caller that only needs a
capped list, such as the workload page with `limit=1000`, still passes a limit. Ordering is unchanged
(longest idle first) with `id` added as a tie-breaker so capped lists are stable.

## Trade-offs and assumptions

- **Memory and time per tick grow with the number of live threads.** The query already scanned the
  whole `threads` table (there is no index on the JSON state), so the extra cost is parsing more rows.
  Live threads are bounded by real outstanding work; finished ones are not read. Assumed acceptable at the
  sizes this server targets (thousands of live threads, SQLite).
- **Not chosen: a bigger cap, or ordering by due time.** A bigger cap moves the cliff; ordering by due
  time would need a different order per ticker (assignment time, review time, auction close) and indexes on
  JSON fields. Both are possible follow-ups if live threads reach tens of thousands.
- The workload page keeps its own `limit=1000`; that is a display cap and is out of scope.

## Tests

`tests/test_tick_backlog.py` builds 501 old idle open threads, then checks that a newer thread's claim
timeout fires and a newer auction closes, and that the store returns all 501 unless capped. All three
fail on `main`.
