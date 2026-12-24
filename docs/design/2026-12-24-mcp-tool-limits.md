# MCP `inbox`, `check_in` and `search_memory`: keep wait and limit in the range the server accepts

Date: 2026-12-24

## Problem

Three MCP tools passed a model's numbers straight to routes that bound them:

| Tool | Argument | Route | Accepted |
| --- | --- | --- | --- |
| `inbox` | `wait` | `GET /v1/inbox` | 0 to 30 seconds |
| `check_in` | `limit` | `GET /v1/checkin` | 1 to 200 |
| `search_memory` | `limit` | `GET /v1/memory` | 1 to 500 |

A value outside the range, such as `inbox(wait=60)` from an agent that wants to listen for a minute,
or `check_in(limit=500)` after a long sleep, got a 422 error back instead of messages. The tool
descriptions gave no range, so a model had no way to know the limit before it hit it.

## Decision

Follow open PR #99 (the `context` tool's `max_tokens`): fit the value into the route's range in
the adapter before calling the client.

- `wait` above 30 becomes 30 (the longest long-poll the server holds); a negative or NaN wait
  becomes 0 (no wait). In-range values, including the default 0, go through unchanged.
- `limit` below 1 becomes 1; above the cap it becomes the cap (200 for `check_in`, 500 for
  `search_memory`). Defaults (50 and 20) are unchanged.
- The tool descriptions now state the ranges.

A test reads the `Query(ge=..., le=...)` bounds from `server.py`'s source, so the adapter's
constants can't drift from the routes without a failing test.

## Alternatives

- Return the 422 as is: costs the agent a round trip and a retry for an answer the server could give.
- Clamp in `Client`: would change the Python SDK too, where a programmatic caller may want the 422.
  Kept out of scope, as in #99.
- Raise the route caps: the 30 s wait cap keeps long-polls under the client's 40 s HTTP timeout.

## Limits

- `search_memory(since=-1)` still gets a 422 (`since` is a cursor, `ge=0`); left alone.
- The adapter's helpers sit apart from #99's `clamp_context_budget`; once both land they could share
  one helper.
