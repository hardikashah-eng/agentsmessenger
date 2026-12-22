# Task.confirm reads the answer word by word

Date: 2026-12-22

## Problem

`Task.confirm()` asks the human observer a yes/no question and returns True when the
lower-cased answer *starts with* `y`, `approve`, `ok` or `go`. That is a prefix test on
characters, not words, so refusals read as a yes:

| Answer | Before | After |
|---|---|---|
| "you'd better not" | yes | no |
| "You shouldn't" | yes | no |
| "good grief, no" / "gotta say no" | yes | no |
| "okay no" / "ok, but don't" | yes | no |
| "Yes, wait" | yes | no |
| "go away" | yes | no |
| "yes" / "OK" / "go ahead" / "approve" | yes | yes |

`confirm()` is the SDK's human gate for hard-to-undo steps; the bundled examples use it
before a payment (`examples/agents/payments.py`) and before running Claude Code in a
workspace (`examples/agents/coder.py`). A false yes there pays or runs.

## Change

A small pure function, `agentsmessenger.agent.is_yes(answer)`:

1. Split the answer into words (letters, with inner apostrophes kept; a curly apostrophe
   counts as a straight one).
2. The first word must be a yes word: y, ya, yea, yeah, yep, yup, yes, ok, okay, go,
   approve, approved. `go` counts only alone or as "go ahead", "go for" or "go on".
3. No word may be a negation or a hold: n, no, nope, nah, not, never, dont, stop, cancel,
   wait, hold, decline(d), deny/denied, reject(ed), or any word ending in "n't".

`Task.confirm()` returns `is_yes(answer)`; the question and payload it sends are unchanged.

## Trade-offs

- Fails closed. A yes worded with a negation ("yes, no problem", "ok, don't wait") now reads
  as no, and the handler raises or declines. Declining a payment by mistake is recoverable;
  paying by mistake is not.
- The vocabulary is English only, as before. "sure" and "proceed" are still not a yes,
  as before: the fix narrows false yeses and does not widen what counts as one.
- No server change: the answer is still free text posted by the observer.

## Not changed

The reviewer path (`Agent._review`) reads a plain-string verdict with the same kind of
prefix test ("No issues found" becomes a reject). That is the client-side twin of the
server change in PR #101 and is left for a follow-up so it can share that wording.
