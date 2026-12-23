# Read cursors past SQLite's integer range return an empty page, not a 500

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

SQLite stores integers as signed 64-bit values. Python's `sqlite3` module raises `OverflowError`
("Python int too large to convert to SQLite INTEGER") when a bound parameter is outside
`[-2**63, 2**63 - 1]`.

The `after` cursor of the three message reads comes straight from a query parameter that the API types
as a plain `int` with no bounds:

- `Store.inbox` (behind `GET /v1/inbox?after=…` and the agent SSE stream),
- `Store.thread_messages` (behind `GET /v1/threads/{id}/messages?after=…`),
- `Store.messages_since` (behind the observer feed and observer SSE stream).

So `?after=9223372036854775808` (or any larger or more negative value) made each of these raise, and
the request returned 500. `limit` has the same hole for Python callers, though the API caps it.

## Fix

A small module-level helper in `store.py`, `_sql_int(n)`, clamps a value into SQLite's INTEGER range.
The three reads clamp `after` and `limit` with it before binding them.

- A cursor past every seq reads as `2**63 - 1`: an empty page, which is what a cursor past the end means.
- A cursor below SQLite's range reads as `-2**63`: every message, the same as any negative cursor today.
- A limit past the range reads as "no practical limit", the same as any very large limit today.

In-range values are unchanged, so no existing behaviour moves.

## Why in the store

Every caller of these reads (HTTP handlers, SSE loops, the bus, internal helpers) gets the fix at once,
and the store is the layer that knows the SQLite limit. Validating at the API alone would leave Python
callers of the store and bus open, and the API is being changed by other open work.

## Trade-offs and assumptions

- Clamping, not refusing: an out-of-range cursor is answered as the nearest bound instead of a 422.
  A client that sends a cursor past the end is told "nothing new", which is true and keeps polling loops
  alive. A 422 at the API could be added later without changing this.
- Negative limits keep SQLite's meaning ("no limit"); refusing `limit < 1` belongs at the API and is
  handled separately.
- Only reads are clamped. Writes keep raising on an out-of-range integer, because silently storing a
  different number would be worse than an error.
