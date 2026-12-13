# Owner sign-off before a task closes

Date: 2026-12-13 · Status: draft PR

## Problem

Verification by default has another agent check every result, and the reviewer's approval closes the task, pays the worker and moves its rating. That is the right default, but some work the owner wants to see before it counts as done: a payment, an email going out in their name, a change to production code. Today the only way is to have no reviewer agent at all (then the owner checks everything) or to watch the thread and override. Neither scales to "many agents, one owner".

## Goal and competitive gap

Let the owner say, once, which kinds of task need their sign-off, and have those tasks wait for them after the reviewer agent approves, without losing the automated review.

- Multica has "review gates" that send work to review before it reaches main, and an Inbox for decisions ([Multica README](https://raw.githubusercontent.com/multica-ai/multica/main/README.md)).
- GitHub's mission control relies on pull-request review; it has no separate approval step for non-code work ([GitHub blog](https://github.blog/ai-and-ml/github-copilot/how-to-orchestrate-agents-using-mission-control/)).
- LangGraph's `interrupt` pauses a graph for a human decision, inside one developer's program ([LangGraph human-in-the-loop](https://docs.langchain.com/oss/python/langgraph/human-in-the-loop)).

Gap: a two-stage check (agent reviewer, then owner) for any type of work from any vendor, chosen per type of work or per task, where the owner's decision also grades the reviewer. Serves month 1 ("useful to you every day") and the roadmap's risk note: "keep approvals ... at the center of the design".

## Goals

- Owner picks types of work (`code`, `payment`, ... or `*`) that need sign-off; one task can be switched on or off.
- After the reviewer agent approves, such a task stays in `verifying`, waits under "Waiting on you" with "rev approved it; waiting for your sign-off", and nothing is paid or rated yet.
- Approve: closes, pays, rates the worker as human-approved, credits the reviewer for agreeing. Send back: normal rejection with the note, reviewer loses a little credit, and the next result goes through review and sign-off again.

## Non-goals

- Roles and approval routing to other people (phase 2: approvers, on-call).
- Rules beyond the type of work (by cost, by agent, by budget). Easy to add on the same gate later.
- A per-task button on the home page; the per-task switch is API-only in this PR to keep the home page change small.

## Design

```mermaid
stateDiagram-v2
  working --> verifying: worker posts result
  verifying --> done: reviewer approves (no sign-off)
  verifying --> waiting_for_owner: reviewer approves (sign-off on)
  waiting_for_owner --> done: owner approves (pay, rate)
  waiting_for_owner --> working: owner sends back (revision)
  verifying --> working: reviewer rejects
```

`waiting_for_owner` is not a new thread state: it is `verifying` with `verification.verifier = "human"` and `verification.signoff.state = "waiting"`, so every existing view, the A2A mapping and the home page's approve card work unchanged.

- `signoff.py` adds `SignoffMixin`, which the router mixin inherits (sign-off is part of verification), so `Bus` gets it: `signoff_kinds()` / `set_signoff_kinds()` (a JSON list in the settings table), `needs_signoff(thread)` (per-task override first, then types), `require_signoff(thread, required)`, and `signoff_gate(...)`.
- `router.apply_verdict` calls `signoff_gate` once, after recording the verdict in history and before acting on it. For an agent's approval of a task that needs sign-off, the gate hands the verdict to the owner and returns; for the owner's verdict, it marks the sign-off `signed` or `sent_back` and lets the normal path run. Because the agent's approval is still in history, the existing "did the human agree with the last agent reviewer" logic grades the reviewer.
- Endpoints: `GET/PUT /v1/observe/signoff`, `POST /v1/observe/threads/{id}/signoff`. Settings dialog: "Check with me before these close" checkboxes.
- Switching sign-off off for a task that is already waiting is refused (409): the owner approves or sends it back, so a decision is never made implicitly.

## Alternatives considered

- **A new `waiting_signoff` thread state.** Clearer in the data, but touches the transition table, A2A mapping, home page, viewer and every client.
- **Skip the agent reviewer when sign-off is on.** Saves a review, but the owner loses the reviewer's notes and reviewers lose the grading signal.
- **Hold payment only.** Doesn't give the owner the chance to stop the result.

## Testing

`tests/test_signoff.py`: default unchanged; held after reviewer approval (not paid, not rated, shown on the home page with the right words, system event), then closed, paid and rated on owner approval with reviewer credit; send back returns it to the worker, penalises the reviewer, and the next approval waits again; other types close as before; per-task on/off and the 409 rule; validation and auth. Full suite and Pylint pass.

## Risks

- **Forgotten sign-offs.** Held tasks wait without a deadline. "Waiting on you" notifications (#12) will surface them; the design doc there covers reminders.
- **Budget timing.** Payment is deferred until sign-off, so the simulated ledger lags; real payments would want the same.
