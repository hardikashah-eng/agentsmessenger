# Quiet hours typed with non-ASCII digits

## Problem

The notification settings accept quiet hours as `HH:MM`, checked by the pattern `^\d{2}:\d{2}$`.
Pydantic runs that pattern with Rust's `regex`, where `\d` matches any Unicode decimal digit, and
`int()` reads those digits too. So full-width `２２:００` (a Japanese or Chinese keyboard) or
Arabic-Indic `٢٢:٠٠` passed validation and was saved as typed.

`in_quiet_hours()` then calls `time.fromisoformat()`, which takes only ASCII digits and raises
`ValueError`. It runs on every notification pass that has something new to send, so:

- the ticker's `safe_tick()` logged the error and sent nothing, every 20 seconds, for good;
- `POST /v1/observe/notifications/run` answered 500.

The owner saw "saved" on the Settings page and then never heard about anything waiting on them.

## Fix

`NotifyPrefs._clock` returns the time it already parsed as ASCII `HH:MM` (`f"{h:02d}:{m:02d}"`).
The same validator runs when settings are read back from the database, so settings saved before
the fix are repaired on the next read without a migration.

## Alternatives

- Reject non-ASCII digits with a 422. Safer for odd input, but the owner typed a valid time and
  the value is unambiguous, so accepting it is kinder.
- Parse leniently inside `in_quiet_hours()`. That would leave non-ASCII values in the API output
  and in anything else that reads them.

## Trade-offs

- The API now returns the ASCII form, not exactly what was sent. Only non-ASCII input changes: an
  ASCII value that matches `\d{2}:\d{2}` is already in this form.
- Other formats (`7:00`, `22.00`) are still rejected, as before.
