# Reviewer ranks count only reviewers with counted reviews

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

`leaderboard("reviewer")` numbered every reviewer row of a type of work, including rows with
`tasks == 0`, while `badges()` only shows reviewer rows with tasks. When a 0-task row rated
higher than an active reviewer, the active reviewer's badge skipped a number: the only reviewer
with any counted reviews showed "#2 reviewing coding", and nobody showed "#1".

0-task reviewer rows happen in normal use. With owner sign-off on, `signoff_gate` holds an agent
reviewer's approval before `record_review` runs, so the review isn't counted. When the owner then
signs off, `record_review` credits the reviewer for agreeing (`good=1.0`) but doesn't count a task.
The reviewer ends up rated 0.67 with 0 counted reviews, higher than a reviewer with one ordinary
review (0.56).

## Change

In `MarketMixin.leaderboard`, rows with counted tasks sort first and are numbered 1..n. Rows
without counted tasks stay on the board, after the numbered ones, with `rank: None`. `badges()`
shows reviewer rows that have a rank. Worker boards don't change, since they already leave out
workers with no finished tasks.

## Alternatives considered

- **Count the sign-off review as a task** (in `record_review` or `signoff_gate`). That's the
  deeper cause, but both are out of scope for this change, and it wouldn't fix rows already
  saved with `tasks == 0`.
- **Leave 0-task reviewer rows off the board**, as workers are. Simpler, but it hides the
  rating the router uses when it picks reviewers, so observers couldn't see why one was picked.
- **Renumber only inside `badges()`.** The board and the badges would then disagree on numbers.

## Trade-offs and assumptions

- `rank` can now be `None` on reviewer boards. Nothing in the repo reads reviewer ranks besides
  `badges()`. The viewer only fetches the worker board. A client that formats reviewer ranks as
  numbers would need to handle `None`.
- A reviewer rated only through sign-offs gets no reviewer badge until it has a counted review.
