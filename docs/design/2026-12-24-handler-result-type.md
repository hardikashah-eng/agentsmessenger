# Name a worker handler's wrong return type instead of posting it

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`Agent._run` (Python SDK, `src/agentsmessenger/agent.py`) turned a worker handler's return value into a
result with `Result(payload=out or {})` for anything that wasn't a `Result` or a `str`. The documented
contract is narrower: `Handler` is typed as returning `dict | Result | str | None`, and the server's
`EnvelopeIn.payload` is `dict[str, Any]`. So a handler that returned anything else:

- a list, tuple, number or `True` (or a `Result` whose payload was a list): the framework posted it as the
  payload, the server refused the message with 422 after the work was done, and the task failed with the
  reason `MessengerError: 422: [{'type': 'dict_type', 'loc': ['body', 'payload'], ...}]`, which doesn't say
  that the handler's return value was the problem;
- a falsy one (`[]`, `0`, `False`): `out or {}` posted an empty result and the thread went to `done`,
  so `return []` "succeeded" with nothing while `return [1]` failed;
- a `Verdict` (a reviewer function registered with `handles`): the payload wasn't JSON-serialisable.

## Fix

`_to_result(out)` maps `None` to an empty result, a `str` to the text, a `dict` to the payload and a
`Result` to itself, and raises `TypeError("handler returned list; a result is a dict, a str, a Result or
None, so wrap it, e.g. {'items': [...]}")` for anything else, or for a `Result` whose payload isn't a dict
(`None` is still allowed there, as the client already sends `{}`). `_run` already turns a handler error
into an `error` reply and `failed` state, so the task now fails before anything is sent, with that reason.

## Alternatives

- Wrap non-dict returns, e.g. `{"result": out}`. Keeps the work, but invents a payload key that nothing
  documents, which reviewers and requesters would then have to know about. Rejected for now; it can be
  added later on top of this check without breaking anyone.
- Keep `[]`/`0`/`False` as empty results. Rejected: the same kind of value would succeed or fail depending
  on whether it's empty.

## Tests

`tests/test_handler_result_type.py` drives `Agent._run` against a fake client that refuses a non-object
payload as the server does. Non-object returns fail with the clear reason; documented returns (dict, str,
`""`, `None`, `{}`, `Result`) still post a result and close the thread as `done`. 10 of its 17 cases fail on
main.

## Follow-ups

- The TypeScript SDK's `toResult` has the same hole for JavaScript callers: an array is an object, so it is
  posted and refused, and a number is dropped silently. Left out here because open PR #193 edits the lines
  next to `toResult`.
