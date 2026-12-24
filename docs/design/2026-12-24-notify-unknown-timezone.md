# Notification settings survive an unknown AMSG_TIMEZONE

Date: 2026-12-24. Status: fix.

## Problem

Until the owner saves notification settings, `Notifier.prefs()` builds the defaults with
`NotifyPrefs(tz=AMSG_TIMEZONE or "UTC")`. `NotifyPrefs` refuses a zone name that the server's time zone data doesn't
know, so a value such as `PST`, a typo, or a name missing from the server's tz data made `prefs()` raise a validation
error. Effects:

- `GET /v1/observe/notifications/settings`, `POST .../preview` and `POST .../run` answered 500;
- the home page's Settings dialog catches that error and leaves out the whole "When something is waiting on you"
  section, so the owner had no way to turn notifications on;
- the server's ticker logged "notification run failed" with a traceback on every run (about every 20 seconds).

Cost caps read the same variable and already fall back to UTC when it names no known zone (`caps.cap_zone`).

## Change

The default `tz` is `caps.cap_zone().key`: `AMSG_TIMEZONE` when the server knows it, otherwise UTC. Saved settings are
unchanged: they are validated when saved, and the home page sends the browser's own zone when the owner saves.

## Trade-offs and assumptions

- An unknown `AMSG_TIMEZONE` falls back to UTC silently, as cost caps do; quiet hours set before saving are then read
  in UTC. Logging a warning was left out to keep one rule for both features.
- `notify` now imports `caps` for the rule; `bus` already imports it, so no new import cycle.
- Recurring tasks still refuse a schedule whose zone is unknown (a clear 422 at creation, not a crash); not changed here.

## Tests

`tests/test_notify_timezone.py`: unknown zone names (an abbreviation, an unknown name, a path, an over-long string)
give UTC defaults and a working run and preview; saving works afterwards; a known zone is still the default and drives
quiet hours; no variable means UTC.
