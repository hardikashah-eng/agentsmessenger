# A2A blocking sends: cap the wait, refuse bad timeouts before sending

Status: proposed (draft PR) · Date: 2026-12-22 · Kind: bug fix

## Problem

`message/send` with `configuration.blocking: true` holds the HTTP request open until the task settles
or `configuration.timeoutSeconds` passes. The README says a blocking send "waits up to 30 s", but the
server took `timeoutSeconds` as given:

- A huge value (`1e9`) or `Infinity` (Python's JSON parser accepts it) kept the request, and a server
  task polling the store every 0.2 s, open until the task finished, or for ever if it never did.
  Any agent with a token could pile these up.
- `NaN` made the deadline comparison false, so the call returned at once while looking like a
  blocking call.
- A value that `float()` can't read (`"soon"`) failed only after the message had been sent, so the
  caller got an error for a send that went through.

## Change

`blocking_wait_seconds(cfg)` in `a2a.py` works out the wait before anything is sent:

- not blocking: 0, and `timeoutSeconds` is ignored, as before;
- default and maximum: `MAX_BLOCKING_WAIT_S = 30` s, the same cap as `GET /v1/inbox?wait=`;
- larger finite values are clamped to 30 s, not refused;
- NaN, ±Infinity, negative numbers, booleans, `null`, numbers too large for a float and strings
  that aren't numbers raise `ValueError`, which the RPC already answers with JSON-RPC 2.0's
  "Invalid params" error (-32602, JSON-RPC 2.0 spec §5.1). Nothing is sent.

## Trade-offs and assumptions

- **Clamp, not refuse, above 30 s.** `/v1/inbox` refuses `wait > 30` (422). `timeoutSeconds` is a
  client hint that A2A peers set freely, so a larger value is honoured up to the cap and the caller
  then polls `tasks/get`, as it would after any timeout. A peer that relied on a longer wait gets
  the task back sooner, still in a non-final state.
- **Negative values are refused.** Before, a negative timeout returned at once. `0` still does that;
  a negative number is treated as a client bug, like the SSE bounds fix in #70.
- **Numeric strings still work** (`"2.5"`), as `float()` accepted them before.
- The cap is a module constant, not a setting; a deployment that needs a longer wait can change it later.

## Tests

`tests/test_a2a_blocking_wait.py` drives the message/send handler against a real `Bus`/`Store`:
a fake clock shows a `1e9` timeout waits 30 s, and each bad value is refused with no thread created.
On main the huge-timeout test fails (the fake clock passes 300 s) and the bad-value tests fail (the
message is sent, or no error is raised); `Infinity` hangs.
