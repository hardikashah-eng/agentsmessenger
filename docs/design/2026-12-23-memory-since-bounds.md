# Memory deltas: a `since` past SQLite's integer range reads nothing instead of failing

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

`GET /v1/memory?since=<rev>` returns the items changed after a revision, tombstones included. The server only
checks `since >= 0`, and `Store.visible_memory` binds it straight into SQLite. SQLite integers are signed
64-bit, so for `since=9223372036854775808` (or any larger number) Python's `sqlite3` raises `OverflowError`
and the request fails with a 500 instead of an empty list. A very negative `limit` passed by a caller hits the
same error.

## Change

`Store.visible_memory` clamps `since` and `limit` into `[-2**63, 2**63 - 1]` before binding them.

- No revision can exceed `2**63 - 1`, so `rev > 2**63 - 1` matches nothing: the same answer the caller asked
  for ("nothing newer than this").
- A `since` below `-2**63` matches every item, the same as any negative `since`.
- `limit` keeps its existing meaning for every value SQLite can hold; past the range it acts as the bound.

The clamp is written inline in `visible_memory` so it doesn't depend on, or collide with, the shared
cursor-clamp helper proposed for the inbox and thread reads in another open PR.

## Trade-offs and assumptions

- Clamping, not a 422: a cursor past every revision is a valid question with an empty answer, and the fix
  stays in the store so every caller (HTTP, MCP, the bus itself) gets it. The server's `since` validation is
  unchanged.
- A negative `limit` still means "no limit" in SQLite; a floor for list limits is a separate change.

## Tests

`tests/test_memory_since_bounds.py` (store and bus level): a `since` above the range, at the bound and below
the range, and a page size above the range. Three of the four fail on main with `OverflowError`.
