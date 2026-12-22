# A2A historyLength: bad values are invalid params, checked before message/send sends

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

The inbound A2A bridge (`POST /a2a/{agent}`) turned `historyLength` into a number with `int()`:
`configuration.historyLength` in `message/send` and `params.historyLength` in `tasks/get`.

- JSON `1e400` parses to float infinity, and `int(inf)` raises `OverflowError`. The RPC handler catches only
  `KeyError`, `TypeError` and `ValueError`, so the caller got an HTTP 500 instead of a JSON-RPC error.
- In `message/send` the value was read after `bus.send`. A bad value (infinity, `"ten"`, `null`) failed the
  call after the message was already delivered: the caller saw an error, the worker got the request anyway.
- Negative values were taken: `msgs[-(-2):]` drops the oldest two messages instead of keeping the newest,
  and `true` was read as 1 and `2.5` as 2.

JSON-RPC 2.0 §5.1 gives invalid method parameters the code -32602; A2A 0.3 types `historyLength` as an integer.

## Change

One helper, `requested_history(holder)` in `a2a.py`, reads `historyLength` from message/send's
`configuration` or from tasks/get's `params`:

- absent, `null` or an empty holder → 20 (the old default);
- a whole number of 0 or more → that number, also written `20.0` or `"20"` (the old code took strings too);
- anything else (infinite, NaN, fractional, negative, boolean, list, object) → `ValueError`, which the RPC
  already answers as -32602. A `configuration` that isn't an object is refused the same way.

`_message_send` calls it on its first line, before anything is sent, so a refused call sends nothing.
`_tasks_get` calls it in place of `int()`.

## Trade-offs and assumptions

- No upper cap. A huge historyLength only means "the whole thread", and slicing handles any size. Open PR #53
  reads history newest-first until it has enough, which also stops at the thread's start.
- Strings of digits stay accepted for compatibility with callers that worked before; fractional numbers and
  `true` are now refused, which a caller relying on `int()` truncation would notice.
- The helper sits after `_tasks_cancel`, and the edits in `_message_send` touch its first and last lines, to
  keep clear of the hunks of open PRs #32, #47, #53, #68 and #81 in the same file.

## Follow-ups

- PR #32's `a2a_inbound.py` reads `int(cfg.get("historyLength", 20))` again in `message/stream`. It runs after
  `_message_send`, which now validates the same value first, so it no longer raises; it could call the helper.
- A non-object `message` (or a `parts` that isn't a list of objects) still raises `AttributeError`, which the
  RPC handler doesn't catch either (HTTP 500). Widening that `except` touches the line PR #47 edits.
