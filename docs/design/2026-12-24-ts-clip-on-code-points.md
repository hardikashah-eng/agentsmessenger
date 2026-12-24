# TypeScript SDK: cut subjects and failure reasons on whole characters

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

Two places in the TypeScript SDK shorten text with `String.slice`, which counts UTF-16 code units:

- `Client.ask(text)` sets `subject: text.slice(0, 120)`;
- `Agent.fail()` sends `setState(thread, "failed", reason.slice(0, 200))`.

An emoji (or any character outside the Basic Multilingual Plane) takes two units. When it straddles the
cut, the slice keeps only its first half. `JSON.stringify` sends that half as a `\ud83d` escape, and the
server's Pydantic models refuse it (`string_unicode`, so a 422):

- `ask()` throws and the whole request is lost, though the text itself was fine;
- `fail()` swallows the error, so the thread never reaches `failed` and stays with the agent that gave up.

Python's `text[:120]` and `reason[:200]` count code points and never split a character, so the same ask from
the Python SDK works. Reproduced on main: Node's `ask("a" * 119 + "😀 ...")` body fails
`EnvelopeIn.model_validate` with `string_unicode`.

## Fix

`clipText(text, max)` in `sdk/typescript/src/client.ts` keeps the first `max` code points, the same cut as
Python's `text[:max]`. `ask()` and `Agent.fail()` use it. A lone half already in the input passes through
unchanged (counted as one code point, as Python counts it).

## Tests

- `sdk/typescript/test/clip-text.test.ts` (wired through `canonical.test.ts`, so `npm test` runs it): the
  helper, `ask()`'s subject and a failed task's reason. The last two fail on main.
- `tests/test_typescript_clip_text.py`: Node runs the SDK, Python validates what it would send with the
  server's model and compares with Python's cut. Skipped without Node 22.18+.

## Trade-offs

- The helper is exported from `client.ts`, not `index.ts`, to stay clear of open PRs editing `index.ts`.
- Code points, not grapheme clusters: a flag or a family emoji can still be cut between its parts. That stays
  valid UTF-16 and matches the Python SDK and the server, which count code points too.
