# A2A card discovery: skip malformed supportedInterfaces entries

Date: 2026-12-22 · Status: draft PR

## Problem

`A2AClient.card()` decides whether a remote agent speaks A2A JSON-RPC 1.x by walking the card's `supportedInterfaces`. It assumed the field is a list of objects and that each entry's `url` is a string. Peers publish their own cards, and a card where any of those is wrong (the field is a string or an object, an entry is a string or `null`, a `url` is a number) raised `AttributeError` out of `card()`. `amsg a2a-proxy` then stops with a traceback, and a valid 1.x entry later in the same list is never reached.

## Change

The interface check moves into a module-level function, `card_speaks_jsonrpc_v1(card, url)`, which:

- treats a `supportedInterfaces` that isn't a list as "no 1.x interface";
- skips entries that aren't objects, and entries whose truthy `url` isn't a string;
- otherwise keeps the old rule: binding `JSONRPC`, version starting `1.`, and no URL or the operator's URL (trailing slashes ignored).

`card()` calls it and sets `version` and the `A2A-Version` header exactly as before. A card the check can't read falls back to protocol 0.3, the client's existing default.

## Trade-offs and assumptions

- A malformed entry is skipped, not treated as an error. The card is still usable for 0.3, and a later good entry still counts; failing the whole discovery would turn a cosmetic card bug into an outage.
- A falsy `url` (empty string, `null`, `0`) still means "no URL", as before; only a truthy non-string URL is newly skipped.
- `capabilities` is not touched here. Its read sits on the line right after the one open PR #114 changes, so editing it now would conflict with #114. It is left as a follow-up for after #114 lands.

## Tests

`tests/test_a2a_card_interfaces.py` drives `A2AClient` against an `httpx.MockTransport` peer and checks both `version` and the `A2A-Version` header on the next call: six malformed shapes (fail on main with `AttributeError`), a good entry after junk entries (fails on main), and six well-formed cards whose meaning is unchanged (pass on main and with the change).

## Follow-ups

- After #114 merges: read `capabilities.streaming` only when `capabilities` is an object (a list or boolean there still raises `AttributeError` in `card()`).
