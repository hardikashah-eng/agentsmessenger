# Schedules keep running through the repeated hour when clocks go back

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

`next_after` turns each wall-clock slot of a rule into a UTC instant with `fold=0`. On a fall-back day
the hour from 1:00 to 1:59 happens twice, and `fold=0` names only the first pass. A schedule that runs
every hour or every few minutes therefore skips the whole second pass.

In America/Los_Angeles on Nov 1 2026, "every 15 minutes" ran at 08:45 UTC (1:45 PDT) and next at
10:00 UTC (2:00 PST): an hour with no runs. "hourly" and cron `*/30 * * * *` lose a run the same way.

## Fix

- A rule whose hour field covers all 24 hours ("every N minutes", "hourly", cron with `*` hours) also
  considers `fold=1` for each slot. It runs in both passes of the repeated hour.
- A rule with fixed hours ("every day at 1:30am", "every 2 hours", cron `30 1 * * *`) keeps `fold=0`
  only, so it still runs once on that day.
- `fold=1` counts only when it names a later instant than `fold=0`, which is true only in a repeated
  hour. In a spring-forward gap `fold=1` names an earlier instant, so it adds nothing there.
- Within a day `next_after` now returns the earliest candidate after `after` instead of the first in
  slot order, because the second-pass instants sort between slot 1:45 and slot 2:00.

This is how cron treats the two kinds of job: wildcard-hour jobs follow real time, fixed-time jobs run
once. Each run's idempotency key uses the UTC due time, so the two 1:15 runs are separate sends.

## Trade-offs and assumptions

- "Runs every hour" is read from the rule (all 24 hours), not from the words the owner typed. A cron
  rule like `0 * * * 1-5` counts as every hour too, which matches cron.
- "Every 2 hours" stays wall-clock: 0:00 PDT, then 2:00 PST, a 3-hour gap on that day. Stepping it in
  absolute time would move it off the even hours for the rest of the day, which owners would notice more.
- Each day's slots are built twice for every-hour rules (at most 288 slots × 2), which is cheap.

## Tests

`tests/test_schedule_fall_back.py`: every 15 minutes, hourly and `*/30` run through the repeated hour;
fixed times still run once; spring forward adds no runs; the `Scheduler` sends a separate thread for
1:45 PDT, 1:00 PST and 1:15 PST.
