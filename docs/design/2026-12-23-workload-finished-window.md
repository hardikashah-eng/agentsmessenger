# Workload: count finished work from its own time window

## Problem

The workload view (`GET /v1/observe/workload`) shows, per agent, tasks done and failed in the last
24 hours and how long tasks usually take (median over the last 7 days). It got those finished
threads from `store.list_threads(500)`: the 500 threads updated most recently, in any state, then
kept only the done and failed ones. Live threads (open, claimed, working, verifying, waiting on a
human) are updated constantly, so with 500 or more of them recently touched, finished threads fall
out of the read. Agents then show "0 done today" and no "usually" figure even when they finished
work an hour ago.

## Change

- `Store.threads_finished_since(since, limit=10000)`: done and failed threads whose `updated_at` is
  at or after `since`, newest first. It filters by state in SQL, so live threads can't crowd it out.
- `Workload.summary` reads finished threads with `threads_finished_since(now - 7 days)`; the 24-hour
  counts and the 7-day median are computed from that set as before. `_suggest` is untouched.

## Trade-offs and assumptions

- `since` is compared as an ISO string against the stored `updated_at`, which `save_thread` always
  writes from `utcnow()`. Callers pass a UTC-aware datetime (workload uses `utcnow()` or the `now`
  it was given). A non-UTC offset would compare wrongly; nothing passes one today.
- The read is bounded at 10,000 finished threads in the window, newest first, so the 24-hour counts
  are the last to be cut. At that scale the 7-day median would be computed from the newest 10,000.
- The query scans `threads` with `json_extract` on state, like `threads_in_states`; no new index.

## Follow-ups (not in this change)

- `costs.cost_summary` filters `list_threads(limit)` by `created_at` in Python and can miss spend
  the same way when many threads were updated recently.
