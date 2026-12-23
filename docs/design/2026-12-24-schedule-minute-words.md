# Schedule descriptions say when a schedule really runs

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`describe()` reads a schedule back to the owner ("Every weekday at 8:00 AM"). The preview, the schedule
list and the `when` field of every task a schedule sends all use it. For a rule that runs every hour, it
turned the number of minutes into an interval without checking that the minutes were evenly spaced:

| Cron | Runs at | Described as (before) |
| --- | --- | --- |
| `0,5 * * * *` | :00 and :05 | Every 30 minutes |
| `*/25 * * * *` | :00, :25, :50 | Every 20 minutes |
| `0,10,20 * * * *` | :00, :10, :20 | Every 20 minutes |
| `5,35 * * * *` | :05 and :35 | Every 30 minutes (no start) |
| `0 */6 * 1 *` | every 6 hours, January only | Every 6 hours (month left out) |

So the owner checks the preview, reads an interval the schedule doesn't keep, and saves it.

## Change

- `_minute_words()` says "Every N minutes" only when the minutes are evenly spaced across the hour, and
  adds "from :MM" when they don't start on the hour. Otherwise it lists the minutes: "Every hour at :00, :05".
- `_every_n_hours()` no longer answers "Every 6 hours" for a rule limited to some months, so the
  description falls through to the general form, which ends "in months 1".

Plain-word schedules ("every 15 minutes", "hourly", "every 6 hours") read exactly as before.

## Trade-offs and assumptions

- Uneven minute lists are listed in full rather than summarised; the five-minute floor keeps the list to
  at most twelve entries.
- "from :05" was chosen over listing both minutes for an offset interval, so "3-59/5" stays one short phrase.
- Months-limited "every N hours" rules now list each time of day, which is longer but correct.

## Not covered

Descriptions of rules with both a day-of-month and a day-of-week (an open PR changes that part of
`describe()`), and the interval check itself (another open PR), are left alone.
