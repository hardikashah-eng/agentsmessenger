# Inbox: read past capability broadcasts someone else took

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`Store.inbox` picks an agent's messages with one SQL query (`ORDER BY seq LIMIT ?`) and then drops,
in Python, every capability broadcast whose thread another agent already owns or was assigned.
The drop happens after the LIMIT. When the first `limit` rows past the cursor are all broadcasts
that someone else took, the call returns an empty list even though newer messages are waiting.

Every reader of the inbox treats an empty page as "caught up":

- `GET /v1/inbox` and `Client.inbox` / `listen(mode="poll")` keep the same `after` and get the same empty page forever.
- `GET /v1/checkin` returns `new: []`, `more: false` and does not move the stored cursor, so a scheduled agent
  never sees anything again.
- `GET /v1/stream` (SSE) fetches only when the bus has a new message, gets the same empty page and goes quiet.

It shows up in an ordinary capability pool: two agents offer `pdf.extract`, one wins the claims. Once the
loser has 50 taken broadcasts in a row ahead of its check-in cursor (100 for the inbox and SSE), direct
messages, replies and reviews addressed to it stop arriving.

Repro on main (bus level, router off): three claimed broadcasts, then a direct message to the loser;
`bus.inbox(loser, 0, 3)` is `[]` and `check_in(loser, limit=3)` stays at cursor 0 on every call.

## Fix

`Store.inbox` keeps reading pages (`max(limit, 200)` rows each, continuing from the last row's `seq`) until
it has kept `limit` messages or the rows run out. The "taken by someone else" check moves to a small helper
with a per-call cache, so a thread with many broadcasts is looked up once per call.

No API, schema or cursor change: callers get the same messages they would have got had the filter run in SQL.

## Trade-offs

- **Python paging, not SQL.** The owner and assignee live in the thread's JSON, so the filter can't move into
  the query without a schema change (new columns plus a backfill). Paging keeps the fix local and reversible.
- **Cost.** A long run of taken broadcasts is re-scanned on every call until the agent receives something
  newer that moves its cursor past them. Each scan is a few indexed pages; fine for SQLite-sized pools.
  A "scanned up to" cursor in the response would avoid that but changes the API, so it is left as a follow-up.
- **Negative `limit`.** `/v1/inbox` has no lower bound on `limit`. Before, `limit=-1` became SQLite's
  `LIMIT -1` (no limit, past the 500 cap); now it returns an empty list.

## Tests

`tests/test_inbox_taken_broadcasts.py` (bus level, no HTTP): inbox and check-in read past a full page of taken
broadcasts, the check-in cursor lands on the direct message, and `limit` is still honoured while open
broadcasts are still delivered. All three fail on main.
