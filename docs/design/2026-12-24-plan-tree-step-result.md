# Plan tree: a finished step shows its own result, not the reviewer's verdict

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

The plan tree (`GET /v1/observe/plans/{id}/tree`, the home page and the thread view) shows each step's
result under the step. Once a step's thread is done, the planner records that result on its next tick.
Until then, the tree reads the step thread itself with `_Reader.last_result`, which took the newest
`result` envelope with text among the thread's **first 500** envelopes.

- **The reviewer's verdict showed as the result.** With verification on (the default), a reviewer
  agent answers the router's review request with a `result` envelope ("Approved: numbers check out").
  That verdict is the newest result when the step closes, so the tree showed it as the step's output.
  The planner's own pick (`Bus.context_pack(...).latest_results`) leaves verdicts out, so the note
  changed to the real result a tick later. While the owner has the plan paused, the planner doesn't
  tick it, and the verdict stayed on the step for as long as the pause lasted.
- **Long threads showed an older result.** Reading only the first 500 envelopes, a step thread with
  more (possible when `max_messages_per_thread` is raised above its default of 200) showed an earlier
  result, or none.
- **A result with only a payload was skipped** for an older one with text, while the planner records it
  as its payload's `result`/`answer`/`summary`/`text` field.

## Change

`plan_tree._Reader.last_result` now:

- reads the thread newest first with `Store.iter_thread_newest_first`, stopping at the first match;
- skips results that answer one of the thread's review requests (`routing.messages[seq].kind ==
  "verification"`), the same rule as `Bus.context_pack` and `a2a._review_verdict_ids`;
- renders the result the way `planner.result_text` does (text, else a text field of the payload,
  else the payload as JSON), so the note doesn't change when the planner records it.

The same reader gives the combined answer's text from the plan's own thread, whose final result is the
planner's `plan_result`; that path behaves as before.

## Trade-offs and assumptions

- `_result_text` repeats `planner.result_text`'s rule instead of importing it: `planner` imports
  `plan_tree`, and this module is kept free of that cycle on purpose (see the comment on `STEP_STATES`).
  If one rule changes, the other should too.
- Newest-first reading stops at the newest result, so a thread is read in full only when it has none.
- An empty result envelope (no text, empty payload) now shows as `{}`, as the planner records it,
  instead of being skipped for an older one.

## Tests

`tests/test_plan_tree_step_result.py` (bus level, no HTTP): an agent reviewer's approval is not shown as
the step's result before or after the planner's tick; a paused plan shows the newest result of a step
thread with more than 500 envelopes; a payload-only result shows as the planner records it. All three
fail on main.
