# The message that starts a thread must fit the thread's budget

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix · Area: guards

## Problem

Every thread has a budget: `budget_usd` on its first message, or the default thread budget ($5.00).
The README says "sends that would exceed it get `402`", and `Guards.check_send` enforces that for every
envelope posted into an existing thread.

`check_send` returned early when there was no thread yet, so the opening envelope was never checked.
`Bus.send` then created the thread and added that envelope's `cost_usd` to it. A request that reported a cost
above its own budget (for example `cost_usd: 2` with `budget_usd: 1`, or `cost_usd: 6` with no budget and the
$5 default) was accepted, and the new thread started over budget.

From then on every send on that thread was refused with `402 budget_exceeded`, even one that cost nothing,
because `spent + 0 > budget`. The router still assigned the work, and the worker could claim it, but it could
never post its result or an error; the thread sat until the observer stepped in.

Reproduced on main at the bus level: the opening request is accepted with `spent 2.0, budget 1.0`, the worker
claims it, and its result is refused with `budget_exceeded` (402).

## Change

`Guards.check_send` checks the opening envelope too, in a new `_check_opening_budget`: the thread's budget is
`budget_usd` from the envelope, or else `GuardConfig.default_thread_budget_usd` (the same rule `Bus.send` uses
when it creates the thread). If the envelope's own `cost_usd` is more than that, it is refused with
`402 budget_exceeded`, as a later send would be. Nothing is stored and no thread is created.

With no budget at all (`default_thread_budget_usd=None` and no `budget_usd`), nothing changes.

## Trade-offs and assumptions

- The check lives in `guards.py`, next to the existing budget rule, rather than in `Bus.send`, which many
  open PRs edit. It repeats `Bus.send`'s one-line "budget or default" rule instead of sharing it; the two
  must stay in step (open PR #86 uses the same rule for routing).
- A client that started threads with an opening cost above the budget now gets a 402 instead of a thread
  that nobody can post to. Raising `budget_usd` on the request fixes it.
- An opening cost exactly equal to the budget is still accepted (same `1e-9` tolerance as later sends); that
  thread has nothing left for paid work, which is what the sender asked for.
- Human (observer) sends don't go through `check_send` and carry no cost, so they are unaffected.

## Not covered (follow-ups)

- Routing still ranks workers against the whole budget, not the budget left after the opening message's cost,
  so a winner's price can be more than what is left. That is a narrower case of the gap PR #86 addresses.

## Tests

`tests/test_opening_send_budget.py`, at the bus level: an opening request or direct message over its own
budget, and one over the default budget, are refused with 402 and start no thread (these three fail on main);
a request within budget still leaves room for the worker's result; a cost equal to the budget is accepted; and
with no default budget there is no limit.
