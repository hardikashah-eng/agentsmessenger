# Progress payload keys are data, not Python argument names

Date: 2026-12-21. Status: implemented.

## Problem

`Task.progress(self, text, **payload)` spreads the payload into Python keyword arguments. A payload key named `text`
(a natural key for a partial draft) or `self` collides with a parameter, and Python raises
`TypeError: Task.progress() got multiple values for argument 'text'`. The handler fails instead of posting its update.

## Decision

`Task.progress(text, /, **payload)`: `self` and `text` are positional-only, so every keyword, `text` and `self`
included, lands in the inform message's payload. Existing calls (`task.progress("reading")`,
`task.progress("step", n=2)`) behave exactly as before. No caller in the repo passes `text=` as a keyword.

This is the same pattern open PR #73 uses for `Task.note` and `Client.blackboard`.

## Trade-offs

- `task.progress(text="...")` (text only as a keyword) now raises `TypeError` for a missing positional argument
  instead of working. No caller in the repo, examples or README does this; the message is positional everywhere.
- Only `progress` changes here. `Task.ask_human(question, timeout=3600, **payload)` and `Task.confirm` have the same
  collision for `question` and `timeout`, but open PR #27 edits the lines next to `ask_human`'s signature, so that fix
  is left as a follow-up to land after #27.

## Checked

`Client.register`, `Client.update_card` and `Agent.connect` take `**card`, but those keywords are card fields by
design. `Client.memories(**filters)` and `Task.shared_memory(**filters)` take fixed filter names.
