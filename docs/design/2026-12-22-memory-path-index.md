# Memory paths: a malformed list index is a 404, not a 500

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`GET /v1/memory/{id}?path=...` (and the SDK's `recall(..., path=...)`) opens one field of a memory value
with a dotted path such as `findings.0.title`. When the current value is a list, `select_path` checked the
segment with `part.lstrip("-").isdigit()` and then called `int(part)`. The check is looser than `int()`:

- `--1` passes (every leading `-` is stripped) and `int("--1")` raises `ValueError`.
- `²` and other superscript digits pass `str.isdigit()` and `int()` raises `ValueError`.
- A segment of more than 4300 digits passes and `int()` raises `ValueError` (Python's digit limit).
- Digits from other scripts (`٣`, Arabic-Indic three) pass and `int()` accepts them, so `findings.-٣`
  silently returned an item.

`ValueError` has no handler in the server, so the first three answer 500 instead of the documented
`404 bad_path`; the last opens a field the caller almost certainly didn't mean.

## Change

A small helper, `_list_index`, turns a segment into a list index only when it is ASCII digits with at most
one leading `-` and at most 18 digits; anything else is "not an index", and `select_path` raises its usual
`GuardError("bad_path", ..., 404)`. A dict key is still matched first, exactly as before, so a key such as
`"--1"` or `"²"` in an object keeps working.

Kept as today: negative indexes count from the end (`findings.-1` is the last item), leading zeros are
allowed (`01` is 1), and out-of-range indexes are 404.

## Trade-offs

- Non-ASCII digits stop working as list indexes. They were never documented, and no client sends them on
  purpose; a stricter, predictable grammar is worth more than that accidental leniency.
- The 18-digit cap is arbitrary but safe: a value is at most `MAX_MEMORY_BYTES` (64 KiB), so no stored list
  has more than five-digit indexes.

## Tests

`tests/test_memory_path.py` (bus level, no HTTP): malformed segments are `bad_path`/404, ASCII and negative
indexes still resolve, and index-looking dict keys still match. Four of its cases fail on main.
