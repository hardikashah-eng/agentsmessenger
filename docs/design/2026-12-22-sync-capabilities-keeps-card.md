# SDK: adding handler capabilities keeps the rest of the agent's card

Status: proposed (draft PR) · Date: 2026-12-22 · Kind: bug fix

## Problem

`Agent.run()` first calls `sync_capabilities()`, which advertises every capability that has a handler.
When a handler adds a capability the card didn't list, it sends `PUT /v1/me`. That endpoint replaces the
whole card, but the SDK rebuilt the card from a fixed list of ten fields written before `skills`, `kind`
and `pickup_window_s` existed. So starting an agent wiped those three fields:

- `pickup_window_s` went back to none, so the router gave a scheduled agent (Muse, Dots) the default
  claim and review windows again and took work away from it before its next check-in.
- `skills` (capability cards) went empty, so routing lost the tags it matches on.
- `kind` went empty, so setup help and connection checks no longer knew what kind of agent it was.

A typical trigger: `Agent.connect("writer", vendor="muse", kind="muse", pickup_window_s=3600)` with no
capability list, then `@agent.handles("text.write")` and `agent.run()`.

## Change

`sync_capabilities` now sends back every field `GET /v1/me` returned except the record-only ones
(`id`, `paused`, `registered_at`, `last_seen`) and the two it sets itself (`name`, `capabilities`).
A field added to the card later is kept without touching the SDK again; a record-only field added later
is ignored by the server, which drops unknown keys when it parses an `AgentCard`.

## Tests

`tests/test_sync_capabilities.py` runs the SDK against the bus with the same JSON round trip the server
does: the card keeps `kind`, `pickup_window_s`, `skills`, rates and hints after a capability is added, the
router's pickup window for the agent stays at its own value, and no `PUT` is sent when nothing changed.

## Trade-offs and assumptions

- An exclude list instead of an include list: new card fields are kept by default. The cost is that a new
  record-only field is also sent back; that is harmless while `AgentCard` ignores unknown keys (it has no
  `extra="forbid"` today). If that ever changes, the exclude list needs the new field.
- `public_key` and `owner` are sent back unchanged, which the bus already accepts (and the owner-lock work
  in flight compares, not refuses).
- Not changed: `Agent.connect` with saved credentials still replaces the card with exactly what the caller
  passes. That is the caller declaring its card on start, so it is left as is; see the PR's follow-ups.
