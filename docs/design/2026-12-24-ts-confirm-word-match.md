# TypeScript SDK: Task.confirm reads the answer word by word

Date: 2026-12-24. Status: proposed (draft PR). Kind: bug fix.

## Problem

`Task.confirm()` in the TypeScript SDK (`sdk/typescript/src/agent.ts`) asks the owner a yes/no question
and returned true when the lower-cased answer *started with* `y`, `approve`, `ok` or `go`. That tests
characters, not words, so refusals read as a yes:

| Answer | Before | After |
|---|---|---|
| "you'd better not", "You shouldn't" | yes | no |
| "good grief, no", "gotta say no" | yes | no |
| "okay no", "ok, but don't", "Yes, wait" | yes | no |
| "go away", "go home", "yesterday maybe" | yes | no |
| "approve? never" | yes | no |
| "yes", "OK", "go ahead", "approve", "yeah, pay it" | yes | yes |

`confirm()` is the SDK's human gate for steps that are hard to undo, such as a payment. A false yes there
pays or runs. The Python SDK has the same bug; open PR #102 fixes it there with `is_yes()`. Nothing
fixes the TypeScript copy, and no open PR touches `sdk/typescript`.

## Change

- New exported pure function `isYes(answer)` in `sdk/typescript/src/agent.ts`, also exported from
  `src/index.ts`. It follows the same rule as `is_yes` in PR #102, so both SDKs agree once that lands:
  1. split the answer into words (ASCII letters, with inner apostrophes kept; a curly apostrophe counts
     as a straight one);
  2. the first word must be a yes word: y, ya, yea, yeah, yep, yup, yes, ok, okay, go, approve,
     approved. `go` counts only alone or as "go ahead", "go for" or "go on";
  3. no word may be a negation or a hold: n, no, nope, nah, not, never, dont, stop, cancel, wait, hold,
     decline(d), deny/denied, reject(ed), or any word ending in "n't".
- `Task.confirm()` returns `isYes(answer)`. The question text and payload it sends are unchanged.
- `test/confirm.test.ts` (added to `npm test`) runs `confirm()` against the fake server with the
  answers above, and checks `isYes` on its own.

## Trade-offs and assumptions

- Fails closed. A yes worded with a negation ("yes, no problem", "ok, don't wait") now reads as no and
  the handler declines. Declining a payment by mistake can be redone; paying by mistake can't.
- English only, as before. "sure" and "proceed" are still not a yes: the fix narrows false yeses and
  does not widen what counts as one.
- The word lists are copied, not shared, because the SDK has no dependencies and can't read the Python
  package. If PR #102's lists change in review, this copy needs the same change.
- Assumed PR #102's rule is the intended one; it was the only written rule for this in the repo.

## Not changed

- `toVerdict()` still reads a plain-string reviewer verdict with a prefix test ("No issues found" is a
  reject). PR #102 leaves the Python twin for a follow-up too.
- `confirm()` does not add `options: ["Yes", "No"]` to the payload as the Python SDK does; the Slack
  card already shows Yes and No buttons for a question ending in "(yes/no)".
