# One capability card per skill id

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`AgentCard.skills` accepted two capability cards with the same `id`. Each part of the messenger then
read a different card for the same capability:

| Reader | Card it used |
| --- | --- |
| Router (`matching_capability`) | either card: it walks every card and matches on the first whose tags fit |
| Published A2A Agent Card (`a2a.agent_card`) | the last one (`{s.id: s for s in skills}`) |
| Home page "good at" (`capability_cards.plain`) | the last one |
| Directory listing (`GET /v1/agents`, `/v1/me`) | both, repeated |

Repro on main: an agent with capability `helper` and two cards for it, "Draft emails" tagged `writing`
and "Fix bugs" tagged `code`. The router sends both writing and coding work to it, while its published
A2A card and the home page say only "Fix bugs" / Coding. Owners see a description that doesn't explain
why it got their writing work, and a remote reader of the A2A card never learns about the writing skill.
A2A describes a skill id as unique, so the listing also republishes a card other A2A tools may reject.

The A2A import path (`skills_from_a2a`) already keeps the first card per id; only cards sent directly
to `POST /v1/agents` or `PUT /v1/me` (or built in Python) could carry duplicates.

## Fix

- `AgentCard` refuses a `skills` list that repeats an id, naming the repeated ids. Through the API this
  is a 422 on register and on update, like the existing "skills must describe the agent's own capabilities".
- Reading an agent back from the store keeps the first card per id before building the `AgentRecord`,
  so an agent saved by an older server still loads (and with it the directory, inbox auth and home page).
  The stored JSON is not rewritten.

## Why refuse instead of silently keeping one

- Any card we pick silently is a guess about which description the author meant; a 422 tells them.
- It is the reversible default: relaxing a 422 later breaks no client, while tightening a silent merge
  later would.
- No built-in path sends duplicates (A2A import and the onboarding cards already produce unique ids),
  so only hand-written cards are affected.

## Trade-offs and assumptions

- An integration that sends duplicate ids today starts getting 422 on register and update. It must drop
  one card. This is a behaviour change for such clients.
- Legacy rows: the first card wins on read. That matches the A2A import's choice; the router's behaviour
  for those agents narrows to the first card's tags.
- Ids are compared exactly (case-sensitive), as capabilities are.

## Tests

`tests/test_unique_skill_ids.py`: model refusal, distinct ids still accepted, 422 on register and update
(needs FastAPI's TestClient), and a database row with duplicate ids written directly that still loads with
the first card, with the router, A2A card and home page agreeing.
