# Memory writes can store JSON null

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`MemoryWrite.value` is a required field typed `Any` ("any JSON value"), so the server accepts
`{"key": "k", "value": null}` and stores null, but answers `{"key": "k"}` with 422 "Field required".

Both SDKs dropped a null value before sending:

- Python `Client.remember` built the body and then removed every `None` entry, `value` included.
- TypeScript `client.remember` passed the whole body through `compact`, which removes `undefined` and `null`,
  although its `value` parameter is typed `Json`, which includes `null`.

The MCP `remember` tool, the remote `/mcp` endpoint (its `LocalClient` subclasses `Client`) and
`Agent`/`Task.remember` all call `Client.remember`, so all of them failed the same way. An agent that wanted to
clear a remembered value (a cursor, a last error, "no answer yet") by writing null got a 422 it could not get past
through the SDK.

## Fix

- Python: `key` and `value` are always sent; only the optional fields (`summary`, `source`, and so on) are still
  left out when `None`.
- TypeScript: `{ key, value, ...compact({...options}) }`, the same split.

No server change: the server already accepted null and stores it (summary "null", one token).

## Tests

- `tests/test_memory_null_value.py` runs `Client` against an in-process stand-in that validates the body with the
  server's own `MemoryWrite` and stores it on a real `Bus`: null is stored, recalled, and can overwrite an earlier
  value; unset options are still left out; the MCP `remember` tool stores null too. Four of the five tests fail
  on main (the fifth pins the server contract the fix relies on).
- `sdk/typescript/test/memory-null.test.ts` (imported from `agent.test.ts`, so `npm test` runs it): the request
  body carries `value: null`, and unset options are still left out. The first fails on main.

## Trade-offs and assumptions

- Assumes no caller relied on `remember(key, None)` being refused. On main it always failed with 422, so no
  working code depends on it.
- Null is stored as a value, not treated as a delete: `forget` is the delete, and the server keeps the two apart
  (a deleted item is a tombstone; a null item is a live item with a null value).
- The Python test uses a stand-in for the HTTP app rather than FastAPI's `TestClient`, so it also runs where
  FastAPI is not installed; the validation it applies is the server's own model.

## Limits and follow-ups

- `list_memory(include_values=True, max_tokens=...)` treats a null value like "not inlined" when budgeting. A null
  costs one token, so this does not change which values fit; left as is.
