# Spend summary: count each dollar once, on the day it was spent

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`costs.cost_summary` (the home page's "this week" headline, `today_usd`, and `GET /v1/observe/costs`) added
up `Thread.spent_usd` for threads **created** in the window. That gave wrong numbers in three ways:

1. **Task breakdowns counted twice.** The planner sets a plan's parent thread `spent_usd` to the sum of its
   steps and merge thread, and those step threads are threads too. A plan whose two steps cost $0.10 each
   showed as $0.40 spent, while the same summary's `by_agent` (summed from messages) said $0.20.
2. **"Today" was spend on threads opened today**, not money spent today. A task opened yesterday that spent
   $1 this morning showed $0 today; a task opened this morning showed all of its spend, even from before.
3. **A long task dropped out of the week.** A thread opened 8 days ago that is still spending counted for
   nothing this week. "Today" also began at UTC midnight while the cost caps' "today so far" begins at
   midnight in the owner's time zone (`AMSG_TIMEZONE`), so the two "today" numbers on the home page could
   disagree.

## Goal

The summary's totals are money spent in the window, counted once, by when it was spent; "today" is the
same day the cost caps use.

## Design

- Totals come from the messages that reported the cost (`Envelope.cost_usd`), each counted by its own
  `created_at`, from the thread it was sent on. A plan's parent has no costed messages of its own, so its
  rolled-up `spent_usd` is never added again.
- A thread is in the window if it was opened in it or spent in it. Threads not updated since the window
  began are skipped without reading their messages (any message updates the thread).
- `today_usd` sums messages sent since local midnight in `caps.cap_zone()`; `total_usd`, `tokens`,
  `by_agent` and `by_kind.cost_usd` sum messages in the window.
- Unchanged: `tasks`, `costliest`, `near_or_over_budget` and the average per finished task still describe
  each task's whole cost (`spent_usd`), because that's what a task row shows.

## Alternatives considered

- **Skip plan parents (threads with `blackboard.plan`) and keep summing `spent_usd`.** Fixes the double
  count but not "today" or the week window, and depends on the planner's internals.
- **Use the cost caps' daily ledger (`spend_daily`).** It is already per day in the owner's zone, but only
  per agent, not per thread or kind, and it only has whole days, so a 7-day window ending now can't be cut
  from it.
- **A SQL query over `messages` with `json_extract`.** Faster at team scale; a store change for numbers
  that are cheap to recompute at personal scale. Left as a follow-up with the Postgres move.

## Testing

`tests/test_cost_summary_window.py` (bus level, no HTTP), all three fail on `main`:
- a two-step plan at $0.10 a step: total and today are $0.20 and equal the per-agent sum (main: $0.40);
- a task opened 10 days ago that spent 10 days ago, yesterday and today: week $0.03, today $0.01, 30 days
  $0.08 (main: nothing, since the task was opened before the window);
- with `AMSG_TIMEZONE=America/Los_Angeles`, spend at 10 PM and 10 AM local on either side of midnight:
  today counts only the 10 AM spend (main: both, by UTC day).

The existing `tests/test_costs.py` expectations (3 tasks, $0.31, 9,400 tokens, by kind, average, window)
still hold; checked locally with an equivalent bus-level script because the HTTP tests need FastAPI.

## Risks

- The summary now reads messages of every thread updated in the window, not only threads with spend.
  Same order of work as before at personal scale (it already read every costed thread's messages).
- Numbers on the home page change for existing data: plans no longer count twice, and today/week follow
  when money was spent. That is the fix, but anyone comparing with yesterday's screenshot will see a drop.

## Trade-offs and assumptions

- Assumes an envelope's `created_at` is when its cost was incurred (agents report cost on the message that
  the work produced). Cost reported late counts on the day it was reported, same as the caps ledger.
- `tasks` still counts plan parents and their steps as separate tasks; the average per finished task still
  uses `spent_usd`, so a finished plan and its steps both weigh in. Left as-is to keep the fix narrow.

## Follow-ups

- Count a plan as one task in `tasks`, `costliest` and the average (the parent), not each step.
- Keep per-day, per-thread rollups as messages arrive (with the Postgres move) instead of rereading messages.
