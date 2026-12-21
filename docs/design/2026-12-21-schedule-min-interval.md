# Schedules: the five-minute floor holds in every hour a schedule runs

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`schedules.py` promises that nothing runs more often than every `MIN_INTERVAL_MIN` (5) minutes. The floor
keeps a recurring task from flooding the router, reviewers and the thread budget with a new thread every
minute.

`_check_interval` only applied the floor when a rule ran in all 24 hours, and the plain-words parser didn't
call it at all. So these were accepted and ran every minute (or a minute apart):

- `* 9-17 * * 1-5`: every minute through the working day (a natural cron line to type);
- `*/1 0-22 * * *`: every minute for 23 hours;
- `0,1 8 * * *` and `every day at 8:00 and 8:01`: two runs a minute apart.

`every minute` and `*/2 * * * *` were refused, so the gap was only in rules that skip at least one hour or
come from the "at" form of plain words.

## Fix

- `_check_interval` lays every run of a day out as minute-of-day slots (`hour * 60 + minute`) and refuses the
  rule when any two neighbours, or the last run and the first run of the next day, are less than 5 minutes
  apart.
- `parse_when` runs the same check on plain-words rules. The plain-words branch moved, unchanged, into
  `_parse_words` so the check sits in one place after it.

Create, preview and the observer API all go through `parse_when`, so all three refuse these rules with the
same 422 `bad_schedule` message ("That runs too often...").

## Trade-offs and assumptions

- **Midnight wrap is counted even when the next day doesn't match.** `0,59 0,23 * * 1` (Monday 23:59, then
  Tuesday 0:00 doesn't run) is refused although its real gap is longer. Working out day-to-day gaps exactly
  needs the day rules (weekdays, days of the month, months); the floor stays simple and errs on the side of
  refusing. The old check counted the same wrap, within the hour.
- **Schedules already saved are not re-checked.** A too-frequent schedule created before this fix keeps
  running until the owner deletes it. Re-validating on load would need a decision about what to do with it
  (pause it? drop it?), which is the owner's call.
- **Daylight saving isn't part of the check.** The floor is on wall-clock times. A time that doesn't exist on
  the spring-forward day maps an hour later (as before), and `next_after` only ever moves forward, so the
  wall times it skips are dropped rather than bunched up.

## Tests

`tests/test_schedule_min_interval.py` builds a `Scheduler` on a real `Bus` and `Store` (no HTTP):
too-frequent rules raise `ScheduleError`, nothing is stored and a tick sends nothing; rules at the floor or
wider (`*/5 9-17 * * 1-5`, `0 8,17 * * *`, `every weekday at 9:00 and 9:05`) are still accepted. Seven of
the twelve cases fail on `main`.
