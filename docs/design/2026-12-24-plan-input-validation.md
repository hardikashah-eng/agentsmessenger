# Plan requests: refuse a blank ask or a bad step up front

Status: proposed (draft PR) · Date: 2026-12-24 · Area: task breakdown (`planner.py`, `PlanIn` and `StepIn`)

## Problem

`POST /v1/observe/plans` and `/v1/observe/plans/preview` take the whole ask (`text`) and, optionally, explicit
`steps`, each either an object (`StepIn`) or a plain string. Three inputs got past the request check:

- **A step written as a string had no checks at all.** `StepIn.text` needs 3 to 4000 characters, but `steps` was
  typed `list[StepIn | str]`, so `"ok"`, `""` or a 5000-character string were accepted as plain `str`.
  `plan_steps` then built `StepIn(text=s)` itself, which raised pydantic's `ValidationError` inside the endpoint.
  The server maps `GuardError`, `NotFound` and `Forbidden` to answers; anything else is a **500**.
- **A blank step was accepted.** `"     "` meets `min_length=3`; `plan_steps` strips it to `""` and would send
  an empty request to an agent as one of the plan's steps.
- **A blank ask crashed `start`.** `text="     "` meets `min_length=3`. With explicit steps nothing else reads the
  text before `Planner.start` takes the subject from `body.text.strip().splitlines()[0]`, which is an
  `IndexError` on an empty string: another **500**, after the request had been read as valid.

## Change

- `StepIn.text` and a string step share one constraint: `Annotated[str, StringConstraints(strip_whitespace=True,
  min_length=3, max_length=4000)]`. Spaces are trimmed first, so a blank step fails the length check.
- `PlanIn.text` gets a validator: at least 3 characters once trimmed. The stored text is not changed.

All three cases are now a 422 with pydantic's field error, before anything is stored or sent.

## Trade-offs and assumptions

- Step text is now stored trimmed. `plan_steps` already stripped it, so the step requests agents receive are
  unchanged.
- The constraint is written out twice (on `StepIn` and in `PlanIn.steps`) rather than as a module-level alias,
  so there is no new name for pylint's naming rules to judge.
- A client that sent a blank or too-short step used to get a 500 or an empty step; it now gets a 422. No client
  in this repository sends explicit steps (the home page sends only `text` and `prefer`).

## Not changed

`plan_steps`, `Planner.preview` and `Planner.start` are untouched (open PRs change them); the fix sits in the
request models, which no open PR edits.
