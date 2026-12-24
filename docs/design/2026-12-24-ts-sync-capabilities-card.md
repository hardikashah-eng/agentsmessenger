# TypeScript SDK: adding handler capabilities keeps the rest of the agent's card

Status: proposed (draft PR) · Date: 2026-12-24 · Kind: bug fix

## Problem

`Agent.run()` in the TypeScript SDK first calls `syncCapabilities()`, which advertises every capability
that has a handler. When a handler adds a capability the card didn't list, it sends `PUT /v1/me`. That
endpoint replaces the whole card (`Bus.update_card` → `Store.update_card` writes the parsed `AgentCard`,
so a missing field takes its default). The SDK rebuilt the card from a fixed list of ten fields, so
starting an agent wiped `skills`, `kind` and `pickup_window_s`:

- `pickup_window_s` went back to none, so a scheduled agent (Muse, Dots) got the default claim and review
  windows and lost work before its next check-in.
- `skills` went empty, so routing lost the tags it matches on.
- `kind` went empty, so setup help and connection checks no longer knew what the agent was.

This is the TypeScript twin of the Python fix in PR #89 (`sync_capabilities`).

## Change

`syncCapabilities` now sends back every field `GET /v1/me` returned except the record-only ones (`id`,
`paused`, `registered_at`, `last_seen`) and the two it sets itself (`name`, `capabilities`), the same
exclude list as #89. `Client.updateCard` already drops `null` and `undefined` values, so unset fields go
back as server defaults, as before.

## Tests

`sdk/typescript/test/agent.test.ts` (already in `npm test`, so `package.json` is untouched): the `PUT`
body keeps `kind`, `pickup_window_s`, `skills`, `rates` and `description` and leaves out record-only
fields; no `PUT` is sent when nothing changed.

## Trade-offs and assumptions

- Exclude list, not include list: card fields added later are kept without touching the SDK. A new
  record-only field would also be sent back; harmless while `AgentCard` ignores unknown keys (no
  `extra="forbid"` today). If that changes, the list needs the new field.
- `public_key` and `owner` go back unchanged, which the bus accepts.
- The exclude list is duplicated in the Python and TypeScript SDKs; there is no shared schema to derive it from.
