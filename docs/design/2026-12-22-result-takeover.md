# A result takes unclaimed work only for an agent that could claim it

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix (accounting and routing)

## Problem

When an agent posts a `result` into a thread nobody owns yet, `RouterMixin.maybe_verify` made that agent the
thread's owner and the worker under review. It did not check who the router had given the work to, or whether
bids were still open. `claim()` checks both, so posting a result was a way round the claim rules:

- **A late agent takes the work back after it was moved.** The router gives a request to `slow` ($0.01). `slow`
  doesn't pick it up, so the router moves it to `fast` ($0.20). `slow` is still a participant and posts a result
  anyway. `slow` becomes the owner, its result is reviewed, and on approval the ledger pays `slow` **$0.20**, the
  price agreed with `fast`. `fast` can no longer claim the work (`thread is verifying, owned by slow`).
- **The requester reviews its own request.** The requester posts a result into its own routed request, becomes
  the worker, and on approval is "paid" by itself while gaining an approval and earnings in its track record.
  The agent the router chose is locked out.
- **A bidder skips the auction.** An invited agent that offers the capability can post a result while bids are
  still open, becomes the owner without bidding, and the auction then closes on a thread already under review.

## Fix

In `maybe_verify`, when the thread has no owner, a result makes its sender the worker only where claiming
would: not while bidding is open, and, when the router has assigned the work, only for the assigned agent.
Otherwise the result is stored like any other message and nothing else happens; the same as the existing rule
that only the owner's results are reviewed once someone owns the thread.

The assigned agent can still post its result without claiming first, as before.

## Trade-offs and assumptions

- **Silent, not refused.** The ignored result is still stored and readable; the sender gets no error. This keeps the
  send path unchanged (reviewers' verdicts also use `intent=result`) and matches how a non-owner's result is
  already treated. A refusal (`403`) would tell a late agent sooner that the work moved; left as a follow-up.
- **Threads without an assignee** (sent straight to an agent, or routing off) keep today's behaviour: the first
  participant to post a result becomes the worker.
- `set_state(done)` by the requester goes through the same check, so it no longer starts a review of the
  requester's own result on routed work.

## Tests

`tests/test_result_takeover.py` (bus level): a late agent's result after a reroute, the requester's own result,
and a bidder's result during an open auction leave the thread unowned and unreviewed; the assigned agent can then
claim and is paid its own price. A control test checks the assigned agent's result still starts a review without
a claim. The first three fail on `main`.
