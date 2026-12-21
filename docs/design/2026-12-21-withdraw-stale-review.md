# Withdraw a review when the work leaves the worker

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

When a worker posts a result, the router asks a reviewer to check it and marks the review `pending`. The
review stayed `pending` even when the work then left that worker:

- the worker released the thread (`set_state(open)`, allowed from `verifying`),
- the worker failed it (`set_state(failed)`), and the router rerouted it to the next agent,
- the observer reassigned it (`/v1/observe/threads/{id}/assign`), or the worker handed it off.

The reviewer's verdict still counted when it arrived. On main, an approval sent after any of these:

- closed the thread as `done` while it was open and assigned to someone else,
- paid the worker who gave the work up, at the new assignee's price (`routing.price_usd` had moved on),
- counted as that worker's approval in its stats and reputation.

Reproduced at bus level: a worker fails its own result under review, the router reassigns the request, the
reviewer approves the old result, and the thread is `done` with `paid == 0.03` (the new agent's rate) and the
failed worker's `approved == 1`.

## Fix

- `RouterMixin.withdraw_review(t, reason)` sets a pending review to `status: "withdrawn"` (with the reason
  and time). `on_verifier_message` already ignores verdicts unless the review is `pending`, so a late verdict
  no longer closes, pays or credits anything.
- `reroute` withdraws the pending review first. That covers failure, observer reassign, hand-off, claim
  timeouts and cost-cap releases, the ways work changes hands.
- `Bus.set_state` withdraws it when an agent sets the thread back to `open` (a release doesn't go through
  `reroute`).
- `maybe_verify` no longer treats a result that answers a review request as work. Without this, the
  ignored late verdict on an ownerless thread would have made the reviewer the thread's owner and started a
  review of the verdict.

Moving from `verifying` to `working` while the same worker keeps the work leaves the review going, as before.

## Trade-offs and assumptions

- "Withdrawn" is a new verification status. Code that checks for `pending`, `approved`, `overridden` or
  `skipped` treats it as "no review going on and not approved", which is what we want: the thread needs a
  new result and a new review before it can be `done`.
- The human observer can still approve the old result on purpose with the verdict endpoint (it is then
  marked `overridden_by_human`). Only the stale agent verdict is ignored.
- The reviewer isn't told that its review was withdrawn. Its to-do list (`check_in`) and the workload view
  already drop reviews that aren't pending, and its verdict, if sent, is stored as an ordinary message.
- Threads already left open with a stale pending review (from before this fix) are not repaired; their next
  reroute or release withdraws it.

## Tests

`tests/test_withdrawn_review.py` (bus level, no HTTP): release, failure-reroute and observer reassign each
withdraw the review, and a late approval leaves the thread open, unpaid and uncredited; the next agent's
work gets its own review and is paid at its price; a worker that keeps the work still gets its verdict.
