# TypeScript SDK: name a worker handler's wrong return type instead of posting it

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`toResult` in `sdk/typescript/src/agent.ts` turns a worker handler's return value into the result the
agent posts. The documented contract (`sdk/typescript/README.md`) is a `Result`, a plain object (the
payload) or a string (the text), and the server's `EnvelopeIn.payload` takes only a JSON object. But the
`HandlerOutput` type also allows `boolean` and `Verdict` (worker and reviewer handlers share one type),
and plain-JavaScript callers get no type check at all. So a worker that returned:

- an array (or a `Result` whose payload is an array): `typeof [] === "object"`, so it was posted as the
  payload; the server refused it with 422 after the work was done, and the task failed with
  `MessengerError: 422: [...dict_type...]`, which doesn't say the handler's return value was the problem;
- a number, a boolean or a `Verdict` (for example a reviewer function also registered with `handles`):
  it fell through to `new Result()`, so an empty `{}` result was posted and the thread went to `done`,
  silently losing the value.

The Python SDK has the same hole; open PR #209 fixes it there with a `TypeError`.

## Fix

`toResult` keeps `null`/`undefined` (empty result), a string (the text), a non-array object (the payload)
and a `Result` (as is; a `null`/`undefined` payload is still allowed, as the client sends `{}`). For
anything else, or a `Result` whose payload isn't an object, it throws
`TypeError("handler returned array; a result is an object, a string, a Result or nothing, so wrap it, e.g. { items: [...] }")`.
`work()` already turns a handler error into an `error` reply and a `failed` state, so the task fails
before anything is posted, with that reason. The message matches the Python fix's wording so the two SDKs
fail the same way.

## Alternatives

- Wrap non-object returns, e.g. `{ result: out }`. Keeps the value but invents a payload key no one
  documents; can be added later on top of this check.
- Keep `0`/`false` as empty results. Rejected: the same kind of value would pass or fail by its value.

## Tests

Two cases in `sdk/typescript/test/agent.test.ts` drive `Agent.dispatch` against a fake server that refuses
a non-object payload as the real one does. Non-object returns fail with the clear reason and nothing else
is posted; documented returns (object, `""`, `undefined`, `null`, `{}`, `Result`) still post a result and
close the thread as `done`. The first fails on main. They live in the existing file because the `test`
script lists files by name and an open PR edits that line.

## Limits

- Objects that serialise to something other than a JSON object (a `Date`, whose `toJSON` gives a string)
  are still posted and refused by the server; a `Map` or `Set` still serialises to `{}`. Checking for
  plain objects only would reject class instances that serialise fine.
