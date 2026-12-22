# Schedules: one failing schedule no longer stops the others

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

`Scheduler.tick()` walks every due schedule in one loop. `_fire()` catches only `NotFound` (no agent)
and `GuardError` (a guard refused the task). Anything else raised by `bus.send`, by `next_after`
(for example a stored time zone the host no longer knows) or by `_save` (a locked or full database)
left the loop. `safe_tick()` logged it, so the server kept running, but:

- every schedule after the failing one in that tick was not sent, and
- the failing schedule's `next_run_at` never moved, so it was the first due schedule again on the next
  tick (every 2 seconds by default) and failed again, holding up the same schedules each time, forever.

## Fix

Each due schedule runs in its own `try`. On an unexpected error the scheduler logs it with the schedule id
and calls `_record_failure()`, which:

1. sets `last_status = "error"` with a plain message that points to the server log;
2. moves `next_run_at` to the next run after now, so the failure isn't retried every tick;
3. if the next run can't be worked out either, pauses the schedule (`paused = True`, `next_run_at = None`)
   and says so in `last_error`; resuming it recomputes the next run and explains a bad time zone;
4. saves, and if even that fails, logs it and moves on to the next schedule.

`tick()` still returns only the ids that were sent. `NotFound` and `GuardError` keep their existing handling.

## Trade-offs and assumptions

- **A failed run is skipped, not retried.** That matches how missed runs already collapse into one; the owner
  sees `error` on the schedule. Retrying with backoff would deliver the run but adds state; left for later.
- **Pausing on an unknown next run** is a judgment call: the alternative, leaving it due, means it fails on
  every tick. Pausing makes the problem visible and is undone by resuming once the cause is fixed.
- If the send succeeded but the save after it failed, the schedule is recorded as `error` even though the task
  went out. The send's idempotency key is per due time, so a retry of that same due time would not send twice.
- `run_now()` is unchanged: it serves one HTTP request, where an error belongs in the response.

## Tests

`tests/test_schedule_tick_isolation.py` (both fail on `main`): a send that raises `RuntimeError` for one
schedule still lets a later schedule run, and moves the failing one to its next run; a schedule with an
unknown time zone is paused while the other schedule runs.
