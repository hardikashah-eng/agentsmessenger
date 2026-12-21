# Reviewer quorum: high-stakes work closes only when two independent reviewers agree

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-09 "Reviewer quorum for high-stakes work"

## Problem

Every result is checked by one reviewer agent before a task closes. For most work that is the right
trade: one extra model call buys a check by a different vendor. For a payment, a change to production
code or a message that goes out in the owner's name, one reviewer's "approve" is one mistake away from a
bad outcome, and reviewers are themselves models that can be wrong, lazy or misled by the result they read.

Today the owner's only stronger check is owner sign-off ([design](2026-12-13-owner-signoff.md)): the owner reads every such result
themselves. That doesn't scale to "many agents, one owner", and it spends the owner's time where a second
independent agent would do.

## Backlog item and goal

MSG-09, "Reviewer quorum for high-stakes work" (March milestone "0.9 trust and replay", P1).

- Verification: two independent approvals are required in tests.
- Validation: a risky result is held until two reviewers agree.

It serves the messenger's goal (an owner of several agents hands out work and has it done, safely) by
letting the owner raise the bar for the few tasks that matter without stepping in on each one.

## Goals

- The owner says once which work is high-stakes: types of work (`payment`, `code`, ... or `*`), and/or a
  budget floor (any task with `budget_usd` at or above it). One task can be switched on or off.
- For such a task, the first reviewer's approval does not close it. It stays in `verifying`, nothing is
  paid and the worker isn't rated, and a **second, independent** reviewer is asked to check the same result.
- **Independent** means: not the first reviewer, and not an agent with the same owner as the first reviewer
  (agents with the worker's owner are already excluded for every review). It holds across reviewer
  timeouts, errors and the review deadline.
- The second approval closes the task as today (pay, rate, owner sign-off if that is on too).
- A rejection by either reviewer is a normal rejection: the work goes back to the worker with the notes.
  The next result needs two fresh approvals.
- With no independent agent left, the owner gives the second approval. High-stakes work is never closed
  unreviewed, even with `human_fallback` off.
- The owner's own verdict still settles any task at any time.
- Offline and deterministic: no new dependency, no new table (one row in `settings`).

## Non-goals

- Quorums larger than two, or weighted votes. Two is what the backlog asks for and what reviewers can
  realistically supply; the record (`needed`) leaves room for more.
- Spot checks of approved ordinary work (the other half of the ROADMAP line). Separate item.
- A settings panel on the home page. This PR is API-only, to stay clear of the home page work in flight.
- Making quorum apply when verification is switched off (`--no-verification`). That switch is explicit
  and documented as not recommended.

## Design

```mermaid
stateDiagram-v2
  working --> verifying: worker posts result
  verifying --> held: reviewer 1 approves (quorum on)
  held --> done: independent reviewer 2 approves
  held --> waiting_for_owner: reviewer 2 approves and sign-off is on
  held --> working: reviewer 2 rejects (revision, approvals reset)
  verifying --> working: reviewer 1 rejects
  held --> done: owner approves (override)
  held --> owner_review: no independent agent left
  owner_review --> done: owner approves
```

`held` is not a new thread state: it is `verifying` with `verification.status = "pending"`, the second
reviewer as `verification.verifier` and `verification.quorum.state = "collecting"`. Every view, the A2A
mapping and the home page work unchanged.

- New module `quorum.py` with `QuorumMixin`, which `RouterMixin` inherits beside `SignoffMixin` (the quorum
  is part of verification), so `Bus` gets it:
  - `quorum_settings()` / `set_quorum_settings(kinds, min_budget_usd)`: one JSON row in `settings`.
  - `needs_quorum(thread)`: the per-task switch (`verification.quorum_required`) first, then types, then budget.
  - `require_quorum(thread_id, required)`: true, false or null (follow the settings); refused on closed tasks.
  - `quorum_gate(...)`: called once by `apply_verdict`, after the verdict is in history and before sign-off.
  - `not_independent_of(reviewer_ids)`: the reviewers so far plus every agent sharing an owner with one.
- The gate keeps `verification.quorum = {needed, result_seq, approvals: [...], state}`. A record whose
  `result_seq` differs from the current result is discarded, so a revised result starts from zero.
  States: `collecting`, `met`, `split` (one approved, the other rejected), `rejected`, `inconclusive`,
  `decided_by_owner`.
- On a first approval the gate credits the reviewer as a normal review does, posts a `quorum_progress`
  event, writes the non-independent agents into `verification.tried` and calls the router's existing
  `_start_review`. Because they are in `tried`, the router's own retry paths (reviewer timeout in `tick`,
  a reviewer's `error`) keep picking independent reviewers without any change to them.
- On the second approval it posts `quorum_met` and lets `apply_verdict` close the task as usual.
- `_start_review` gets one condition: with no reviewer and `human_fallback` off, a task that needs a quorum
  goes to the owner instead of closing as `skipped`.
- Endpoints (observer only): `GET`/`PUT /v1/observe/quorum`, `POST /v1/observe/threads/{id}/quorum`.

## Alternatives considered

- **Ask both reviewers at once.** Halves the wait, but the second reviewer is paid even when the first
  rejects, and `verification` holds one pending verifier; two would touch every reader of it (check-in,
  context packs, home page, A2A). Sequential reuses all of that.
- **Second reviewer from a different vendor, strictly.** Stronger independence, but with two or three
  reviewer agents it often leaves nobody. Owner independence is the hard rule; vendor stays a ranking
  preference (against the worker's vendor, as today).
- **A split goes straight to the owner.** Saves a revision round when reviewers disagree, but the worker
  loses the rejecting reviewer's notes. The normal path already escalates to the owner after
  `max_review_rounds`.
- **Reuse owner sign-off.** Sign-off is "the owner checks"; a quorum is "a second agent checks". Both can
  be on, in that order.

## Testing

`tests/test_quorum.py` drives the bus directly (no network) and uses a fake clock (`tick(now=...)`) for
the timeout case:

- default unchanged: one approval closes, no quorum record;
- first approval held (not paid, not rated, event posted, reviewer credited), second independent approval
  closes and pays, both in history;
- a same-owner reviewer is not independent, so the owner is asked; owner approval closes;
- the second reviewer rejects: back to the worker, `split`, and the revised result needs two new approvals;
- the second reviewer times out: the replacement is independent of both earlier reviewers;
- an unclear first verdict escalates as before; the owner can settle a held task;
- quorum then sign-off; `human_fallback` off never closes high-stakes work unreviewed;
- budget floor, per-task switch, validation, closed tasks; the HTTP API and its auth.

## Risks

- **Slower high-stakes work.** One more review round trip (bounded by the per-reviewer timeout and the
  overall review deadline, which still hands the task to the owner when it expires).
- **More cost.** One more reviewer call per high-stakes result. Reviewers' cost caps still apply: a capped
  reviewer is skipped.
- **Owner as fallback.** In a small fleet the owner may often be the second reviewer. The progress event
  says why, so the owner can add a reviewer from another owner.

## Trade-offs and assumptions

- Sequential reviews over parallel ones: simpler and cheaper, slower.
- "Independent" is defined by agent and owner, not by vendor or model. Two agents with different owners
  but the same underlying model count as independent.
- The first approver gets the usual reviewer credit at once; the worker is rated only once the quorum
  decides. Human verdicts grade the last agent reviewer, as today.
- Switching the quorum off for a task that is already collecting approvals is allowed: the owner may lower
  the bar, and the next approval then closes it.
- Budget floor compares `budget_usd`, not the agreed price or spend so far.

## Follow-ups

- A home page control and a "2 of 2" badge on held tasks.
- Prefer a different vendor from the first reviewer as well as from the worker (a ranking change in the
  router, kept out of this PR to avoid overlap with the classifier work).
- Quorum rules by agent or by price; spot checks of approved ordinary work.
- Count quorum outcomes (splits) in reviewer ratings: a reviewer that approves what an independent one
  rejects is a signal worth weighing.
