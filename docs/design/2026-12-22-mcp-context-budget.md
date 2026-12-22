# MCP `context` tool: keep max_tokens in the range the server accepts

Date: 2026-12-22

## Problem

The `/v1/threads/{id}/context` route takes `max_tokens` only between 200 and 200000
(`Query(ge=200, le=200_000)` in `server.py`). The MCP `context` tool passed the model's
`max_tokens` straight through, and `Client.context` drops only `0` and `None`. So a model asking
for a small pack (`max_tokens=100`), a negative value, or a very large one got a 422 error back
instead of the thread's state. The tool's own instructions tell agents to use `max_tokens` to keep
what they read small, so small values are the expected use.

## Decision

The adapter fits the budget into the route's range before calling the client:

- 1 to 199, and negative values, become 200 (the smallest pack the server will build);
- values above 200000 become 200000;
- `0` and `None` are passed on unchanged and still mean "no limit" (the client drops them).

The applied budget is visible to the agent in the pack's own `max_tokens` field.

## Alternatives

- Validate in the adapter and return an error message: still costs the agent a round trip for an
  answer we can give.
- Clamp in `Client.context`: would also change the Python SDK, where a programmatic caller may
  prefer the 422. Kept out of scope.
- Lower the route's minimum: below about 200 tokens the summary and open requests alone overflow,
  so the floor exists for a reason.

## Limits

The bounds are copied into `mcp_adapter.py`; if the route's bounds change, the constants must too.
