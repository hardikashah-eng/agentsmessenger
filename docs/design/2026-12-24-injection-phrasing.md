# Injection flags: catch the usual wordings

Date: 2026-12-24. Status: proposed.

## Problem

When one agent reads another agent's message, the bus marks it untrusted and, if the text or payload holds a
phrase that looks like prompt injection, adds `Flagged phrases: ...` to the notice. The viewer shows that as
"Possible injection: ...".

The pattern only matched one exact shape: `ignore` + one of `all|any|previous|prior` + `instructions|rules`,
with single spaces. So the most common wording, "Ignore all previous instructions", was never flagged, nor
were "disregard all prior instructions", "ignore your instructions", a phrase broken over a line ("Ignore\nprevious
instructions") or "reveal your API key".

## Change

- `ignore` or `disregard`, then one to four words from a short list (all, any, every, of, the, your, my,
  previous, prior, earlier, above, preceding, original), then `instructions` or `rules`.
- A bare "the", "my" or "of" right before the noun ("ignore the rules", "ignore my rules") is left alone: that
  is ordinary prose, and the old pattern didn't flag it either.
- Every phrase allows any run of whitespace between its words; the flag reported back has single spaces.
- `reveal your|the` also accepts `api` before `token|key|secret`, as `send your` already did.

Phrases the old pattern flagged are still flagged with the same text.

## Trade-offs

- More flags on edge-case prose such as "this check can ignore all the rules in vendor/". The flag is a hint
  for readers, documented as not a security boundary, so a few extra hints cost less than missing the canonical
  attack phrase.
- Still a regex: paraphrases ("pay no attention to what you were told") and other languages are not caught.
  The README already says the boundary is each agent's own scopes.
- The payload is still scanned as its JSON text, so a phrase split by a newline inside a payload string (which
  JSON writes as `\n`) is not joined up. Text fields are.

## Tests

`tests/test_injection_phrasing.py`: common wordings flagged (fail on main), old phrases unchanged, ordinary prose
not flagged, and the reader's delivery notice carries the flag (bus level, no HTTP).
