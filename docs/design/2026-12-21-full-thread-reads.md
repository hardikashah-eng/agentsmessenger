# Long threads: read the latest messages, or all of them

Date: 2026-12-21

## Problem

`Store.thread_messages(thread_id, after, limit)` pages forward from the start of a thread. Several readers
called it once with `after=0` and a large limit (`10_000`, or `500` on the home page) and then treated the
result as the whole thread. Past that limit the newest messages were simply not there:

| Reader | What went wrong past the limit |
| --- | --- |
| `home.Home._last` (500) | "Waiting on you" showed an old question, or the generic fallback; "Done" showed an old result |
| `notify.Notifier._last` (10,000) | The digest asked the owner about an old question or an old result |
| `bus.Bus._done_needs_review` (10,000) | An agent's "done" sent its *first* result for review, not its latest |
| `bus.Bus.context_pack` (10,000) | Open requests, latest results and "recent" came from the start of the thread |
| `a2a.thread_to_task` (10,000) | A2A `history` and `status.message` were old messages; later artifacts were missing |
| `costs.task_cost` (10,000) | The per-agent cost breakdown undercounted |
| `market.check_delivery` (10,000) | The delivery record's cost and tokens undercounted |

## Change

Two store readers that page, so no single limit cuts a thread short:

- `Store.iter_thread(thread_id, page=500)`: every message, oldest first, `page` rows per query. For readers
  that need a total or every result.
- `Store.iter_thread_newest_first(thread_id, page=500)`: newest first, `page` rows per query. For "the latest
  message of some kind": the caller stops at the first match, so a short scan is the common case.

Each reader above moves to the one that matches what it needs.

## Trade-offs and assumptions

- `context_pack` now loads the whole thread into memory (it used to stop at 10,000). Its open-request and
  "answered" logic needs every message to be right. A very long thread costs more memory per pack; bounding
  that properly needs an index of open requests, which is a larger change.
- A "latest of kind" search with no match reads the whole thread, page by page (the home page used to stop at
  500). Threads waiting on a person have a question and threads under review have a result, so this is rare.
- Pages are read without a transaction. A message appended mid-scan may or may not be included, as before.
- Page size 500 matches `thread_messages`' default.

## Not changed here (open PRs touch these lines)

- `costs.cost_summary` (#44 rewrites it), `planner._failure_reason` (#45), `handoff` (#52 fixes it with
  `last_messages`). The new `iter_thread` / `iter_thread_newest_first` helpers are the drop-in fix for each
  once those land. #42 adds a new `thread_messages(t.id, 0, 10_000)` read in `bus.py` that has the same
  limit.
