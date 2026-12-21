# Plans with long asks: keep the planner's messages inside the envelope limit

Date: 2026-12-21. Status: proposed. Touches `planner.py` only.

## Problem

An envelope's `text` may be at most 20,000 characters (`EnvelopeIn.text`). The planner built three
messages without checking that:

- a step's request: the step, plus "Context from the whole request: " and the whole context, plus the
  note that earlier results are data. An ask near its own 20,000-character limit (a long background
  paragraph, then a numbered list in order) pushes the second step past the limit;
- the plan's result, which stitches up to 8 step results of up to 4,000 characters each.

Building the envelope raised a validation error that nothing caught. Inside `Planner.tick()` that
stopped the whole tick, and the failing plan was never saved, so it stayed the oldest working thread
and failed first on every tick: no plan after it moved again. A long stitched result was worse: the
parent was already saved as done, so the owner got a finished plan with no answer.

## Change

- `TEXT_MAX` is read from `EnvelopeIn.text`'s `max_length`, so the planner follows the model.
- A step's request is clipped to fit: the context goes first (it is the least specific part), then the
  step's own words. The note that earlier results are data, not instructions, is never cut. The full
  step stays in `payload.task` and earlier results in `payload.inputs`, as before.
- The plan's result text is clipped to `TEXT_MAX`; the result's `payload.result` keeps the whole answer.
- `tick()` advances each plan on its own: if one plan raises, it is logged and the others still move.
  Retrying is safe because each step and the merge are sent with an idempotency key.

## Trade-offs and assumptions

- Clipping loses the end of a long context in the step's text. Agents that need the whole ask can't
  get it from the step today either (the ask is kept out of the payload on purpose, so the router
  classifies the step by its own words). Assumed acceptable; a reference to the parent's ask is a
  possible follow-up.
- A plan that keeps raising for another reason is logged on every tick rather than failed. Failing it
  automatically would hide a bug as a user-facing "failed" plan; logging keeps it visible.
- Readers that show only `text` see a clipped result ending in "…"; the full answer is in
  `payload.result` of the `plan_result` message.

## Left for later

The "planned" note that `start()` posts lists every step and can pass the limit too (for example 8
explicit steps of about 2,600 characters each), which makes `start()` fail after the parent thread is
saved; the next tick still sends the steps. Clipping it is a one-line change on the same line that the
open request-classifier PR (#31) edits, so it is left out here to keep the two PRs free of conflicts.

## Tests

`tests/test_plan_long_ask.py` (bus level, no HTTP): a dependent step of a long ask is sent with its
context clipped; an over-long step is clipped and keeps its full text in the payload; a long stitched
answer is posted with the whole answer in the payload; one plan that raises doesn't stop the others.
All four fail on `main`.
