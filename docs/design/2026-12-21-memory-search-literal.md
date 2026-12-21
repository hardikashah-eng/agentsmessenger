# Memory search matches the query literally

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`Store.visible_memory` (behind `GET /v1/memory?q=`, `Client.memories(q=...)` and the MCP `search_memory` tool)
built its filter as `key LIKE '%' || q || '%'` without escaping the query. In SQL `LIKE`, `%` matches any run of
characters and `_` matches any one character, so:

- `q="user_id"` also returned `userXid`, `user-id` and `user.id` (memory keys allow `_`, `.`, `-`, `:` and `/`);
- `q="50%"` also returned "500 users signed up";
- `q="%"` or `q="_"` listed every item the reader may see.

Visibility rules were still applied, so nothing leaked across agents; the bug is wrong results, which an agent
then acts on (for example, recalling the wrong key and reading the wrong value).

## Fix

- A small helper, `_like_contains(text)`, escapes `\`, `%` and `_` with a backslash and wraps the result in `%...%`.
- Both `LIKE` clauses (key and summary) now say `ESCAPE '\'`.

Behaviour that stays the same: the match is still a substring match on the key or the summary, and still
case-insensitive for ASCII letters (SQLite's default `LIKE`). The query is still passed as a bound parameter.

## Tests

`tests/test_memory_search.py` works at the bus and store level (no HTTP):

- `user_id` matches only `user_id` (and `USER_ID` still matches it);
- `50%` matches only the 50% summary, and `%%` matches nothing;
- a backslash in the query matches a literal backslash.

The first two fail on main.

## Trade-offs and assumptions

- Assumes no caller relied on `%` or `_` as wildcards. Nothing in the repo, the docs or the MCP tool description
  presents `q` as a pattern; the docs call it a search. A caller that wants wildcards would need a new parameter.
- Escaping in Python rather than using `instr()` keeps the existing case-insensitive behaviour; `instr()` is
  case-sensitive and would have changed results for mixed-case queries.
- The store is SQLite only; the `ESCAPE` clause is standard SQL, so a later Postgres backend could keep it.
