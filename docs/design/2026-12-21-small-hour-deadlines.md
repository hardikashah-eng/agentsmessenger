# Assign box: "by 5:30" is the afternoon, like "by 5"

Status: proposed (draft PR) · Date: 2026-12-21 · Area: plain-language assign box (`plain_ask.py`)

## Problem

The assign box reads a deadline from the task text. A bare small hour already means the afternoon:
"by 5" is 5 PM, because nobody hands out work in the morning to be done by 5 AM. That rule only fired
when no minutes were written, so the same hour with minutes went the other way:

- "fix it by 5" said at 7 AM: due today 5:00 PM.
- "fix it by 5:30" said at 7 AM: due **tomorrow 5:30 AM** (5:30 AM today had passed, so it rolled a day).

The owner sees "Due tomorrow 5:30 AM" in the preview, or, if they don't look, the agent gets a
deadline twelve hours late, and the thread's due time, workload view and reminders all follow it.

## Change

In `_deadline`, an hour from 1 to 7 written without am/pm means the afternoon whether or not minutes
follow it. A leading zero ("by 05:30", "by 07:30") is read as a 24-hour time and keeps its morning
reading. Hours from 8 up, and anything with am/pm, are unchanged.

## Trade-offs and assumptions

- Assumes the afternoon reading is the right default for 1:00 to 7:59 with no am/pm, as the existing
  rule already assumes for bare hours. Someone typing "by 6:45" at 6 AM meaning this morning now gets
  6:45 PM; they can write "6:45am" or "06:45". The preview shows the reading before anything is sent.
- A leading zero is taken as a 24-hour signal. "by 0" or "by 00:30" stays at midnight (before, a bare
  "by 0" became noon, which was a side effect of the old `h <= 7` test).
- Nothing reads the time of day the owner is typing at; that stays out of scope.

## Tests

`tests/test_plain_ask.py::test_a_small_hour_with_minutes_means_the_afternoon_like_a_bare_one` covers
"5:30", "7:45", "friday 4:30", "07:30", "05:30", "9:15" and "5:30am". It fails on main ("by 5:30"
comes back as tomorrow 5:30 AM).

## Follow-ups

- Open PR #63 handles "by tonight at 9"; it edits the lines just below this one and merges cleanly with it.
