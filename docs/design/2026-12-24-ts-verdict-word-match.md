# TypeScript SDK: read a reviewer's text verdict by its first whole word

Date: 2026-12-24
Scope: `sdk/typescript/src/agent.ts` (`toVerdict`, new private `approvesText`)

## Problem

A reviewer handler registered with `agent.reviews(...)` may return a plain
string. `toVerdict` turned that string into approve/reject by prefix:
`["approve", "yes", "pass", "lgtm"].some((w) => text.toLowerCase().startsWith(w))`.
Prefixes match inside longer words, so these all approved the work:

- "yesterday's numbers are wrong"
- "passing on this one, too risky"
- "password is printed in the log"
- "yes, but the tests fail"

The SDK then sends `{"verdict": "approve"}`, and the server trusts that field
(`parse_verdict` reads the structured verdict before any text), so a reviewer
that meant to reject closes the thread as approved.

## Change

`approvesText` reads the first line, splits it into words (an apostrophe or
hyphen keeps a word whole, so "pass-through" is one word) and approves when:

- the first word is an explicit approval: approve, approved, approves, pass,
  passed, passes, lgtm; or
- the first word is "yes" and the first line is not a question and has no
  "but", "however" or "except".

Everything else rejects. This is the same reading as the server-side
`verdict_from_text` proposed in open PR #101 for the text of a reply, minus
its approve-on-"ok"/"accept"/clean-bill phrases (see trade-offs).

## Trade-offs and assumptions

- Fails closed. An unclear string becomes a reject, which sends the work back
  for revision or to a human; a wrong approve would close the thread on bad
  work. The SDK must pick approve or reject (it cannot send "unsure"), so
  where the server would return `None` the SDK rejects.
- Same word list as before, as whole words plus -ed/-es forms. "ok",
  "accept" and clean-bill phrases such as "No issues found" are still
  rejects here; widening approvals is left to a separate change so this one
  only removes false approvals.
- Only the first line is read for hedges; later lines are notes. The whole
  string is still sent as the verdict's notes.
- The object form (`{ verdict: "approve" }`) keeps its `startsWith("approve")`
  check; that field is the documented `approve | reject` value.
- `approvesText` is not exported, so `src/index.ts` (edited by PR #191) is
  untouched. Tests go through `Agent.dispatch`.

## Tests

`sdk/typescript/test/agent.test.ts`, "a reviewer's text verdict is read by its
first whole word": a table of approving and rejecting strings dispatched
through a fake server. It sits mid-file (after the boolean/object verdict
test) because `npm test` lists test files explicitly and PR #191 edits that
line; PR #192 appends at the end of the same file.

## Follow-ups

- The Python SDK has the same prefix check in `Agent._review`
  (`src/agentsmessenger/agent.py`); it should get the same reading.
