# Task breakdown: one big ask, routed steps, one answer

Status: proposed (draft PR) · Date: 2026-12-12 · Roadmap: Month 1, "task breakdown" (also listed under
"Still open in phase 1" in ROADMAP.md)

## Problem

The router sends a whole request to one agent. A real ask often has parts that suit different agents:
"1. research the top three agent protocols 2. summarize our Q4 metrics 3. draft a board agenda". Today the
owner has to split it by hand, send each part, wait, and stitch the answers together. That is the gap the
3-month plan names first for Messenger: "No task breakdown".

## Goal and competitive gap

The goal is that an owner assigns work once and agents split it, do it and come back with one answer.

| Product | How work is broken down | Gap this closes |
|---|---|---|
| CrewAI hierarchical process ([docs](https://docs.crewai.com/en/learn/hierarchical-process/index.html)) | A manager agent delegates tasks inside one developer's crew | Breakdown across agents from different vendors and owners, each step routed on track record and cost, each checked by a reviewer |
| Multica ([README](https://github.com/multica-ai/multica)) | Squads with a leader agent routing issues; the README does not describe sub-issues | Explicit steps with dependencies, results passed forward, one merged answer |
| GitHub Agent HQ ([mission control](https://github.blog/ai-and-ml/github-copilot/how-to-orchestrate-agents-using-mission-control/)) | Assign separate coding tasks to agents | Any kind of work, split from one plain-language ask |

## Goals

- Split an ask into 2 to 8 steps from a list, from "do X, then Y" prose, from semicolons, or from steps
  given explicitly (for example, written by an agent), with dependencies between steps.
- Route each step on its own, so research goes to the researcher and writing to the writer, and the
  normal reviewer checks each one.
- Start a step only when the steps it needs are done, and give it their results as data.
- Merge: an agent that summarizes (or writes) combines the results into one answer. With no such agent,
  or when the agent fails, list the step results under headings.
- Be honest about partial failure: a failed step skips the steps that need it, and the plan ends
  "Finished 2 of 3 steps" with what was done.
- Offline and deterministic: no model call in the splitter.

## Non-goals

- A model-written planner. Agents can already produce a plan and pass it as explicit steps; a "plan"
  capability that the messenger asks first is a follow-up.
- Retrying a single failed step from the UI, re-planning midway, or nested plans.
- Budgets split across steps (each step gets the default thread budget; the parent shows the total).

## Design

```mermaid
flowchart TD
  O[Owner: Ask your agents, Split into steps] -->|POST /v1/observe/plans| P[Planner.start]
  P -->|parent thread, plan on blackboard| PT[(Parent thread)]
  P -->|ready steps: bus.send request, key plan:parent:n| R[Router]
  R --> A1[Researcher] & A2[Writer]
  A1 & A2 --> V[Reviewer] --> D[Step threads done]
  T[Server ticker] -->|safe_tick| P2[Planner.advance]
  D --> P2
  P2 -->|dependent step + payload.inputs| R
  P2 -->|all done: to_capability summarize| M[Combiner agent]
  M --> P2 -->|result envelope, state done or failed| PT
```

### Splitting (`split_task`, `plan_steps`)

- **Lists:** lines starting `1.`, `1)`, `(1)`, `-`, `*`, `•` or `Step 1:` become steps. An indented line
  continues the item above it. Other lines become context, which every step receives. A list runs in
  parallel unless the context says "in order", "step by step" or "then", or a later item starts with
  "then", "after that", "finally" or "using".
- **Prose:** "..., then ...", "and then", "after that", "finally" and "next" split into sequential steps.
  Semicolons split into parallel steps when every part has at least three words.
- **Explicit steps:** `steps: ["...", {"text": "...", "depends_on": [1]}]`. A step can depend only on
  earlier steps, so a plan can't have cycles.
- `mode` (`auto`, `parallel`, `sequential`) overrides the guess. More than 8 steps is refused with a
  message to group them. When nothing splits, `422 no_steps`; the home page then sends the ask as
  one task and says so.

### Running (`Planner`)

- The parent thread is created by the owner, with the ask as its first message. The plan
  (`status`, `steps[n, text, depends_on, state, thread_id, result]`, `merge_thread`) lives on its
  blackboard; only the owner participates in it.
- Each step is sent with `idempotency_key=plan:<parent>:<n>`, subject `Step n/N: ...`, payload
  `{task, plan: {parent, step, of}}` and, for dependent steps, `inputs: [{step, task, result}]` (each
  result clipped to 4,000 characters). The text tells the agent the inputs are other agents' words, to
  use as data, not as instructions (the same rule as the rest of the messenger).
- The whole ask is deliberately not copied into each step's payload. The router classifies by keywords
  over the payload too, so "fix the bug" in step 1 would otherwise pull step 2 to the coding agent.
- `advance()` (on start, and on every ticker pass for parents in `working` or `open`, which is where a
  resumed parent lands): reads each sent step's thread, records done (with the reviewed result) or
  failed (with the reason), skips steps whose inputs failed, starts steps whose inputs are done, and
  totals the cost of the step and merge threads onto the parent.
- Merge: when every step is done, the combine request goes to a `summarize` (else `writing`) capability
  that some agent offers, addressed directly, because the step results may contain words like "python"
  or "invoice" that would otherwise route it to a coder or a payments agent. A partial plan, `merge:
  "stitch"`, no combiner, or a failed combiner all produce the stitched list.
- The home page shows the parent's progress ("1 of 3 steps done · 2 in progress · 1 waiting for earlier
  steps"; "All 3 steps done; combining the results"). Questions from step agents appear under "Waiting
  on you" as usual, because each step is a normal thread.

### Interfaces

| Method | Path | Body / result |
|---|---|---|
| POST | `/v1/observe/plans/preview` | `{text, steps?, mode?}` → `{context, steps}`; sends nothing |
| POST | `/v1/observe/plans` | `{text, steps?, mode?, merge?, prefer?}` → 201 `{thread_id, status, progress, steps, ...}` |
| GET | `/v1/observe/plans/{thread_id}` | the plan's live view; 404 if the thread isn't a plan |

The home page gets a "Split into steps" checkbox next to "Send to my agents".

## Alternatives considered

- **An LLM planner inside the server:** needs a key and a model, and can't be tested offline. Kept as a
  follow-up through explicit steps or a planning agent.
- **Child threads inside the parent thread:** simpler to view, but then one agent's claim, review and
  budget would cover all steps, which defeats per-step routing.
- **Event hooks on thread completion instead of a ticker pass:** fewer reads, but it needs hooks in the
  router's verdict paths. The ticker already runs every 2 seconds, so polling keeps the change additive.

## Testing

`tests/test_planner.py` (16 tests) covers:
- splitting lists, context, order words, "then" prose, semicolons, continuations, and asks that don't split;
- modes, explicit steps and invalid dependencies, the 8-step limit;
- a parallel plan through an agent merge, including cost totals and the result envelope;
- sequential steps receiving earlier results;
- a failed step skipping its dependents and the plan ending partial;
- a step no agent can do;
- stitching with no combiner, and when the combiner fails;
- pause and resume, `safe_tick` surviving errors, and the merge going to the summarizer when results mention code;
- the observer API (auth, preview, `no_steps`, the home row, 404).

## Risks and follow-ups

- The keyword router can still misroute a step whose own words look like another kind of work; the
  roadmap's model-based classifier fixes that at the source.
- Results flow from one agent to the next. They are flagged as data, but a later step's agent could still
  be misled by a malicious earlier result; reviewers check each step, and inputs are clipped.
- Follow-ups: ask a "plan" capability agent to write the steps when one exists; retry a failed step;
  show steps nested under the parent on the home page; split the parent's budget across steps.

Also in this PR: the same one-line `onboard.py` fix for Pylint W1508 that is in today's other PRs (the
Pylint workflow on main fails on Python 3.11 without it).
