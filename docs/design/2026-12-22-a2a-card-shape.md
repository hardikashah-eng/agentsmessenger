# A2A card discovery: a 200 that isn't a card object is "no card here"

Date: 2026-12-22 · Status: draft PR

## Problem

`A2AClient.card()` tries four well-known paths and takes the first 200 response as the agent card. It then calls `.get()` on the parsed body. When a peer answers 200 with JSON that isn't an object (a list, a string, a number) the method raises `AttributeError: 'list' object has no attribute 'get'`. When it answers 200 with a body that isn't JSON at all (a catch-all HTML page, common behind static hosts and SPAs) it raises `JSONDecodeError` and stops, without trying the remaining paths.

Callers handle "no card" as `RuntimeError` (the method's own error). `amsg a2a-proxy` crashes with a traceback on an `AttributeError`, and a valid card at a later path (for example the legacy `agent.json`) is never reached.

## Change

In `card()`, a 200 whose body isn't JSON, or is JSON but not an object, is skipped like a 404: discovery moves to the next well-known path. If no path yields an object, the existing `RuntimeError("no agent card at …")` is raised, so every caller's existing handling applies.

## Trade-offs and assumptions

- Skipping, rather than failing on the first bad body, means a later valid card wins. The assumption is that a non-object at one path is a misconfigured or catch-all route, not a deliberate signal.
- The error message is unchanged; it doesn't say that a path answered with a bad body. Kept as is so log matching and tests that look for "no agent card" still work.
- Nested shape checks (a `capabilities` or `supportedInterfaces` entry that isn't an object) are left out of this change; see follow-ups.

## Tests

`tests/test_a2a_card_shape.py` drives `A2AClient` against an `httpx.MockTransport` peer: list, string, number and boolean bodies, an HTML body, and a bad first path followed by a valid card at `agent.json`. All seven fail on main and pass with the change.

## Follow-ups

- `card()` still assumes `capabilities` is an object and each `supportedInterfaces` entry is an object; a malformed card with those fields wrong raises `AttributeError`.
