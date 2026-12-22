# Rate reviewers only on the result they judged

Date: 2026-12-22 · Status: draft PR

## Problem

When the owner (the human observer) decides a result, `record_review` compares the decision with
the most recent agent verdict in the thread's review history and rates that reviewer: +1 if they
agree, β += 2 if not. It did not check that the agent verdict was about the same result.

Reproduced on main (`tests/test_reviewer_rating_same_result.py`):

1. The coder posts result 1. Reviewer `rev` rejects it, correctly.
2. The coder posts a fix (result 2), and it goes to `rev` again.
3. `rev` doesn't answer in time and there is no other reviewer, so the owner checks result 2 and approves it.
4. `rev`'s reviewer rating takes the full disagreement penalty (β 1 → 3) for a result it never saw.

The same happens after a review deadline hand-off. A reviewer who catches a real problem is
punished whenever the fix later reaches the owner, so the reviewers who are best at rejecting bad
work are ranked lower, and their verdicts count for less.

## Change

- `apply_verdict` (router.py) records `result_seq` in each review-history entry: which result the verdict judged.
- `record_review` (market.py) only compares the owner's verdict with an agent verdict on the same
  result. With none, no reviewer is rated.
- History entries saved before this change have no `result_seq`; they still match, so threads in
  flight behave as before.

## Behaviour kept

- Owner overrules a reviewer on the same result (two rejections, then the owner approves): the reviewer still loses credit.
- Sign-off: a reviewer approves, the owner signs off on that result: the reviewer still gains credit.

## Trade-offs and assumptions

- A verdict judges the thread's `verification.result_seq` at the time it is given. That is the result the review request was sent for.
- Legacy entries are treated as matching rather than skipped, so a thread already in this state
  before the upgrade can still mis-rate once. Skipping them would silently stop rating in-flight threads.
- The verdict history grows by one integer per entry.

## Tests

`tests/test_reviewer_rating_same_result.py`: no rating for a result the reviewer never judged (fails
on main); a same-result overrule still counts; history records `result_seq` (fails on main).
