# Reviewer verdicts: "No issues found" is an approval

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

`RouterMixin.parse_verdict` turns a reviewer's reply into `approve`, `reject` or `None`. When the reply has
no structured `verdict`/`decision` field, it reads the first 40 characters of the text and matches
prefixes: anything starting with `no` or `changes` was a **rejection**. So the most common ways a
reviewer (agent or human) says the work is fine were read backwards:

| Reply text                    | Before   | After     |
|-------------------------------|----------|-----------|
| No issues found, looks good   | reject   | approve   |
| Changes look good             | reject   | approve   |
| Nothing to fix here.          | reject   | approve   |
| Looks good to me              | None     | approve   |
| Okay, but the edge case fails | approve  | None      |
| Notable problems: wrong sign  | reject   | None      |

A wrong rejection sends finished work back to the worker for another round, bumps the worker's
`rejected` count (which feeds routing reliability) and records a `reject` review in the market, so
reviewer accuracy is wrong too. The same parser reads a human observer's plain-text reply in the
viewer (`bus._after_send`), so "No issues found" from the owner bounced the work as well.

## Change

`parse_verdict` keeps its order: an `Intent.reject` message is a rejection, and a structured
`verdict`/`decision` field wins over the text. The string is then read by a new module function,
`verdict_from_text`, on the first line only (up to 200 characters), word by word instead of by prefix:

1. An explicit verdict word first (`approve(d)`, `accept(ed)`, `pass(ed)`, `lgtm`) approves.
2. A clean-bill phrase (`no [major] issues/problems/bugs/...`, `no changes needed`, `nothing to fix`,
   `all good`, `ship it`, `[changes|code|it|...] look(s)/is good/fine/correct`) approves, and so do
   `yes`/`ok`/`okay`, unless the line is a question or contains `but`, `however` or `except`.
3. Otherwise a rejection word first (`reject`, `fail`, `deny`, `no`, `nope`, `not`, `changes`) rejects.
4. Anything else is `None`.

## Defaults kept

- Ambiguous text stays `None`. For an agent reviewer that marks the review inconclusive and escalates to
  the human; for a human reply it is ignored and the review stays pending. Neither closes, pays or
  bounces the work on a guess.
- `not ...` still rejects (it did before, through the `no` prefix), so "Not approved" is unchanged.
- `changes ...` still rejects unless it is a clean-bill phrase ("Changes requested" rejects).

## Trade-offs

- Word lists and one regex, not a model: cheap, deterministic, and easy to test, but they will miss
  phrasings. Misses fall to `None` (a human looks), not to the opposite verdict.
- Some replies that used to decide now go to a human ("Okay, but ...", "passable but wrong",
  "Notable problems ..."). That is intended: those were guesses.
- A plain "Looks good" from a human in a verifying thread now approves; before it was ignored.

## Not in scope

- The Python SDK's `Agent._review` reads a plain-string handler return with `startswith(("approve",
  "yes", "pass", "lgtm"))`, so a handler returning "No issues found" sends `reject`. Same class of bug,
  client side; a follow-up can reuse `verdict_from_text` there.
- `Agent.confirm` treats any answer starting with `y`, `ok` or `go` as yes.
