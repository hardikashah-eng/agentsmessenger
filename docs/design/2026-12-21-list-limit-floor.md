# List endpoints refuse a limit below 1

Date: 2026-12-21

## Problem

Four list endpoints capped `limit` from above but not from below:

| Endpoint | Cap |
| --- | --- |
| `GET /v1/inbox` | 500 |
| `GET /v1/memory` | 500 |
| `GET /v1/observe/threads` | 500 |
| `GET /v1/observe/feed` | 1000 |

The value goes straight into SQLite's `LIMIT ?`, and SQLite reads a negative
limit as "no limit". So `limit=-1` returned every row and walked past the cap
(600 messages came back from an inbox capped at 500 in a store-level repro).
`limit=0` returned nothing, and on `/v1/inbox` with `wait=30` it held the long
poll for the full 30 seconds while messages were already waiting.

## Change

Add `ge=1` to the four `limit` query parameters, the same floor `/v1/checkin`
already has. Bad values now get a 422 before they reach the bus or store.

## Trade-offs

- The floor sits at the HTTP edge, not in `Store`. In-process callers of
  `Store.inbox`, `messages_since`, `list_threads` and `list_memory` can still pass
  a negative limit. Those are internal, and open work already edits
  `Store.inbox`, so this change stays out of the store.
- A client that sent `limit=0` on purpose to get an empty list now gets a 422.
  No caller in the repo does that.
