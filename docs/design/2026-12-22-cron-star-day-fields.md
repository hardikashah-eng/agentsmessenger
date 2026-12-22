# Cron day fields: a "*" day field means a day must match both

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

A cron schedule has two day fields, day-of-month and day-of-week. The scheduler ran a day that matched
either field whenever both were restricted. Vixie cron (the cron most people learn from) does that only
when both fields are written as plain values, lists or ranges. When either field starts with `*`, as in
`*/2`, it runs only on days that match both.

So `0 9 */2 * 1` ("Mondays on odd days") ran on every odd day of the month and every Monday: about
18 runs a month instead of two. `0 9 */1 * 1`, which cron reads as "every Monday", ran every day. The
plain-words description hid it too, because it left the weekdays out: "Every month on day 1, 3, 5, ...".

## Change

- `Rule` gains `days_match_both` (default `False`). `matches_day` ANDs the two day fields when it is set and
  ORs them as before when it isn't.
- `parse_cron` sets it when either day field starts with `*` and both fields are restricted.
- A `*`-led day field that still covers every day (`*/1`) is stored as "any day", as cron treats it.
- `describe` names both day fields: "Every month on day 1, 15, and every Friday" for the either reading,
  "Every Sunday that falls on day 1, ..., 7 of the month" for the both reading.

Plain-words rules never set both day fields, so they are unchanged.

## Trade-offs and assumptions

- Vixie cron (and cronie, which most Linux systems ship) is the reference: its parser marks a day field
  whose first character is `*` and then ANDs the two fields. Other crons may read these expressions
  differently.
- The flag is a new field on a stored model rather than a re-parse of `when` on load. Schedules saved before
  this change load with `False` and keep their old (wrong) reading of `*`-led day fields until they are
  created again. Re-parsing on load would fix them but changes the load path for every schedule; left as
  a follow-up.
- A field counts as `*`-led by its first character, as in Vixie cron, so `*/2,1` is `*`-led too.

## Tests

`tests/test_cron_star_day_fields.py`: next runs for `*/2` in each day field, `*/1` as any day, plain lists
still ORed, the description, and a schedule that keeps the reading after a restart. All fail on main.
