# Route replay: malformed recordings fail as a clear error

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

`amsg route-replay --db FILE` reads routing notes and thread records back out of SQLite. The CLI reports
`OSError`, `ValueError` and `sqlite3.Error` as `route replay: …` with exit code 2. Two kinds of bad
record escaped that path and ended in a Python traceback (exit 1):

- A routing note whose `created_at` has no UTC offset, next to a claim message that has one.
  `_pickup` subtracted the two and raised `TypeError: can't subtract offset-naive and offset-aware datetimes`.
- A recorded candidate without an `agent` field. `load_routes` read `candidates[0]["agent"]` and raised `KeyError`.

Related shapes failed the same way: a non-string timestamp (`AttributeError` on `.endswith`) and a
`routing` or `verification` field that is not an object (`AttributeError` on `.get`).

## Change

All checks live in `route_replay.py`; `cli.py` is unchanged.

- `_timestamp` parses one recorded time and rejects a value that is not a string.
- `_pickup` rejects a pair where one time has a UTC offset and the other doesn't. Two offset-free times
  still subtract as before.
- `_candidates` returns the recorded shortlist and rejects a shortlist that is not a list of objects with
  a string `agent`.
- `load_routes` rejects a thread record that is not an object, or whose `routing` or `verification` is
  not an object.

Each raises `ValueError` naming the route (thread id), so the CLI prints `route replay: route '…' …`.

## Trade-offs

- Fail closed, not skip. One bad route stops the whole replay, as `replay_routes` already does for bad
  offers. Skipping would silently shrink the sample a policy comparison is based on.
- Mixed offsets are rejected rather than assumed UTC. The messenger always writes UTC with an offset, so a
  missing one means the record was edited or came from somewhere else; guessing could skew pickup times.

## Tests

`tests/test_route_replay_malformed_records.py` edits a real recording and checks each bad shape raises
`ValueError`, the CLI exits 2 with `route replay:` and no traceback, and a clean recording still loads.
