# A non-object JSON-RPC error from an A2A peer is an RPC error, not a proxy crash

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`a2a_stream.rpc_result` reads a peer's JSON-RPC response for `A2AClient.call` and for every SSE frame
(`frames`). When the response has an `error` member it raised `RuntimeError(f"A2A RPC error {code}")`, reading
the code with `body["error"].get("code")`. JSON-RPC says `error` is an object, but peers write their own
responses, and a string (`"error": "boom"`), a number, `null`, a list or a boolean there made `rpc_result`
raise `AttributeError` instead.

What callers saw on main:

- Streaming peers (`capabilities.streaming: true`, or a thread already `working`): `A2AProxy._handle_stream`
  catches `httpx.HTTPError`, `ValueError`, `RuntimeError`, `KeyError` and `TypeError`, not `AttributeError`.
  The error left `A2AProxy.handle`, and `Client.listen` (used by `A2AProxy.run` and `amsg a2a-proxy`) has no
  handler around it, so one malformed error frame stopped the proxy for every thread. The thread was left
  `working` with a `dispatching` marker and no `dispatch_unconfirmed` hand-off; a `GetTask` lookup that came
  back that way left a started task with no `bridge_interrupted` note.
- Blocking peers: the broad catch in `handle` posted `A2A proxy error: 'str' object has no attribute 'get'`.

## Fix

`rpc_result` takes the code only when `error` is an object, and otherwise raises
`RuntimeError("A2A RPC error (malformed error member)")`. Any `error` member is still an error, as before.
The proxy's existing `RuntimeError` paths then apply: an unconfirmed dispatch asks a human once and is never
resent, a started task gets one `bridge_interrupted` note, and the blocking path reports a clean RPC error.

## Trade-offs and assumptions

- The peer's own error text is not put in the message. `_handle_stream` already avoids publishing arbitrary
  server text, and the blocking path posts `str(ex)` into the thread.
- An object error keeps today's text (`A2A RPC error <code>`, `None` when the code is missing).
- `"error": null` counts as an error. JSON-RPC allows only one of `result` and `error`, and treating the key's
  presence as the signal is what main did for objects.

## Limits and follow-ups

- Other non-object fields from peers (agent card `capabilities`, task `status.message`) are covered by open
  PRs #82, #114 and #115, not here.
- `Client.listen` still lets any handler exception end the loop; that is a wider change.
