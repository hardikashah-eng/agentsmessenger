# Route preview and observer replies: refuse bad input with 422, not 500

Date: 2026-12-24
Scope: `src/agentsmessenger/server.py` (`RoutePreview`, `HumanMessage` request bodies)

## Problem

Two endpoints build an `EnvelopeIn` inside the handler from a body model that has none of the
envelope's limits:

- `POST /v1/route/preview` (`Client.route_preview`, the MCP `preview_route` tool): `RoutePreview.prefer`
  was any string and `text` had no length limit. `EnvelopeIn` allows only
  `balanced|cheapest|quality|fastest` and at most 20,000 characters, so `prefer="cheap"` or a long
  pasted ask passed the body check and then raised pydantic's `ValidationError` in the handler.
- `POST /v1/observe/threads/{id}/messages` (the observer's reply box): `HumanMessage.text` had no
  length limit, so a reply over 20,000 characters did the same.

FastAPI turns only request validation into a 422. A `ValidationError` raised by handler code is an
unhandled exception, so the caller got `500 Internal Server Error` with no reason, the server logged a
traceback, and an MCP client saw a server failure instead of "pick one of these values".

## Change

The two body models carry the envelope's limits:

- `RoutePreview.text`: `max_length=20_000`; `RoutePreview.prefer`: the same pattern as
  `EnvelopeIn.prefer` and `TaskBody.prefer`.
- `HumanMessage.text`: `max_length=20_000`.

Bad input is now refused by FastAPI's request validation: 422 with the field and the reason, before
anything is ranked or stored. Valid input behaves exactly as before.

## Trade-offs and assumptions

- The limits are repeated in the body models rather than read from `EnvelopeIn.model_fields`; this
  matches how `TaskBody` already repeats them. If the envelope limit changes, these must change too.
  The tests pin the 20,000 boundary on both sides, so a drift shows up as a failing test.
- `capability` and `payload` are left alone: `EnvelopeIn` puts no limit on either today.
- A preview with no agent able to take the work still answers 404 (and 402 at a cost cap), as before;
  whether a preview should answer 200 with no candidates is a separate question.

## Tests

`tests/test_body_limits.py`: the two body models refuse what an envelope refuses and accept the
boundary values (these fail on `main`); over HTTP, an unknown `prefer` and over-long text on the
preview are 422, a valid `prefer` still ranks the agent, and an over-long observer reply is 422 and
stores no message while a 20,000-character reply is still 201.
