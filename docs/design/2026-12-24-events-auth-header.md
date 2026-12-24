# The SSE stream follows the same auth and error rules as other calls

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix (Python SDK)

## Problem

Every call in the Python `Client` goes through `_req`, which adds `Authorization: Bearer <token>` only
when the client has a token. `Client.events`, the Server-Sent Events stream that `listen()` uses by
default (`mode="sse"`, and so `Agent.run()`), built its own headers and always sent
`Authorization: Bearer {self.token}`. With no token that is the literal string `Bearer None`.

- A client whose token is set on the `httpx.Client` it is given (`headers={"Authorization": ...}`)
  rather than through `token=` could call `me()`, `send()`, `inbox()` and the rest, but the stream sent
  `Bearer None` in place of that header, so `events()` and `listen()` got `401 invalid agent token`.
- With no token anywhere, the server was asked to authenticate the agent token `"None"`.

`events()` also raised `MessengerError(status, r.text)`, so its errors carried the server's raw JSON
(`401: {"detail":"invalid agent token"}`) where every other call gives the detail
(`401: invalid agent token`), and `err.body` was a JSON string instead of the detail value.

The TypeScript SDK already sends the header only with a token and unwraps `detail` for every call,
streams included.

## Fix

In `events()`:

- add `Authorization` only when `self.token` is set, as `_req` does;
- on an error answer, read the body as JSON and pass its `detail` (or the body, or the text when it
  isn't JSON) to `MessengerError`, as `_req` does.

`_req` itself is unchanged.

## Tests

`tests/test_events_auth_header.py` drives `Client` over `httpx.MockTransport`: the stream and
`listen()` work with a token set on the http client; no token sends no header; `token=` still wins over
the http client's header; a stream error reads like the same error from `me()`; a non-JSON error keeps
its text. Four of the six fail on main.

## Trade-offs and assumptions

- `MessengerError.body` for a stream error changes from the raw JSON text to the detail value. Code that
  ran `json.loads(err.body)` on a stream error would now get a `TypeError` or `JSONDecodeError`; nothing in
  this repository does, and the new value matches every other call.
- The error handling repeats `_req`'s three lines instead of sharing a helper, to keep the change off lines
  that open PRs (#88, #112) rewrite.
- No server change: the server already answers 401 for a missing or invalid token; the fix is that the
  client no longer sends a wrong one.
