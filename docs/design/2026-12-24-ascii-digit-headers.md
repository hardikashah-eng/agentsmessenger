# Numeric headers take ASCII digits only

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

Two request headers were parsed with `str.isdigit()` and then `int()`:

- `slack.verify_request`: `X-Slack-Request-Timestamp`, before the five-minute skew check.
- `InboundA2A._parse_event_id`: the number after the epoch in an A2A `Last-Event-ID` (`tasks/resubscribe`).

`isdigit()` is true for characters `int()` refuses or reads differently:

- superscripts such as `²` (U+00B2): `isdigit()` is true, `int()` raises `ValueError`. Starlette decodes header
  bytes as latin-1, so a raw `0xB2` byte in the header arrives as exactly this character.
- a run of more than 4,300 ASCII digits: `int()` raises `ValueError` (Python's integer-string limit). A few KB
  fits in a normal header.
- other scripts' digits (`١`, fullwidth `１`): `int()` reads them as numbers.

On main both raised out of the handler, so the Slack interactivity endpoint and A2A resubscribe answered 500
instead of `401 bad_timestamp` and a fresh snapshot. Reproduced at function level:
`verify_request("s", {"X-Slack-Request-Timestamp": "²", ...}, b"")` raises `ValueError`, as does
`_parse_event_id(f"{epoch}.²")`.

## Fix

- Slack: the timestamp must match `[0-9]{1,15}` (Slack sends a 10-digit Unix time). Anything else is
  `bad_timestamp`, the answer a non-numeric timestamp already got.
- A2A: the event number must be ASCII digits, at most 18 long, or the id is treated like one from another
  process: the client gets a snapshot instead of a replay.

No new error codes, no change for well-formed requests.

## Trade-offs

- A length cap rather than `try/except ValueError`: with ASCII digits and a bounded length, `int()` cannot fail,
  so there is no dead exception path. 15 and 18 digits are far above any real timestamp or event counter.
- Other `isdigit()` then `int()` sites (owner session cookie, agent and observer SSE `Last-Event-ID` in
  `server.py`) have the same shape but are left for a separate change: open PRs edit those lines or the lines
  next to them.
