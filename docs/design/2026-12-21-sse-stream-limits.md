# SSE stream limits: refuse negative `timeout` and `max_events`

Date: 2026-12-21

## Problem

`GET /v1/stream` and `GET /v1/observe/stream` take `timeout` (seconds) and `max_events`.
The SDK and tests use `0` to mean "no limit", but neither parameter had a lower bound, and
`_sse` tested them for truthiness:

- `timeout=-1` closed the stream on the first tick, after sending only the backlog.
- `max_events=-1` closed the stream after one event.

A caller who reads "0 means no limit" may reasonably try `-1` for the same thing and get
the opposite. `Client.listen(mode="sse", wait=-1)` passes `wait` as `timeout`, so it
reconnected in a tight loop, hitting the server several times a second. Poll mode already
refused the same value, because `/v1/inbox` has `wait: ge=0`.

## Change

- Both endpoints declare `timeout: Query(0, ge=0)` and `max_events: Query(0, ge=0)`, with a
  description saying 0 means no limit. A negative value is a 422, like `/v1/inbox?wait=-1`.
- `_sse` treats any value `<= 0` as no limit (`> 0` checks instead of truthiness), so an
  internal caller can't reintroduce the early close.

## Trade-offs and assumptions

- Assumes no client relies on `-1` to get "backlog then close"; `timeout` with a small
  positive value, or `max_events`, does that explicitly.
- No upper bound on `timeout`: streams are meant to stay open, unlike the long-poll `wait`
  (capped at 30 s).
- `NaN` is refused by the `ge=0` check; `inf` is accepted and means "never time out".
