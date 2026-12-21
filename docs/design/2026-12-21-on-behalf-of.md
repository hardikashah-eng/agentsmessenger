# Check `on_behalf_of` on an agent's own sends

Date: 2026-12-21. Follow-up named in PR #40 (delegated tokens, MSG-15): "`on_behalf_of` is enforced only on
delegated sends, not yet on the agent's own sends." Built on `main` without #40's code.

## Problem

Every envelope can say who the work is for (`on_behalf_of`). Until now nothing checked it: any agent could
write any name there. A confused or prompt-injected agent could post a request "on behalf of the CFO", and the
agents that pick the work up, and the owner reading the thread, had no way to tell a real principal from an
invented one. For an owner who runs several agents that hand work to each other, "who asked for this" is the
first thing they want to trust.

## Goal

An agent may say its work is for someone only when the messenger can back that claim; the owner can see the
claims it can't back, and can choose to refuse them.

## Goals

- Check `on_behalf_of` on every send an agent makes with its own token (native API, MCP, A2A: all go
  through `Bus.send`).
- Back a claim with what the messenger already knows: the agent itself, its owner, people the owner listed
  for it, and, in an existing thread, whoever the thread is already for.
- Roll out safely: a mode that lists unbacked claims before one that refuses them.
- Let other features (delegated tokens) grant a principal for one agent in one thread.
- Never edit an envelope: a signed envelope is accepted or refused exactly as signed.

## Non-goals

- Proving that a person really asked (that needs company sign-in, MSG-14 / PR #39).
- Checking the owner's own sends or the messenger's system notes.
- Changing the store schema, the auth path or the SDK.

## Design

New module `src/agentsmessenger/principals.py`, called from `Bus.send` with one line (after the
thread-participation check, before anything is stored) and mounted in `server.py` with one line.

An agent may act on behalf of:

1. itself (id or name);
2. its card's `owner`, unless the owner turns `trust_card_owner` off (an agent token can edit its card);
3. people the owner listed for it: `PUT /v1/observe/agents/{agent}/principals`;
4. in an existing thread, whoever the thread is already for: anyone an earlier envelope was sent on behalf
   of, the thread's creator (id, name, owner; or `human` when the owner started it), `human` once the owner
   has written in it, the agents taking part, and anyone granted with `grant_in_thread(store, thread, agent, p)`.

`system` is never a principal an agent may claim. Names compare without case or surrounding spaces; the
stored envelope keeps what was sent.

Modes (`PUT /v1/observe/principals {"mode": ...}`, or `AMSG_ON_BEHALF_OF` until the owner picks one):

| mode | backed claim | unbacked claim |
|---|---|---|
| `audit` (default) | accepted | accepted, listed for the owner (last 50) |
| `enforce` | accepted | refused `403 on_behalf_of_not_allowed`, listed |
| `off` | accepted | accepted, not listed |

Endpoints: `GET/PUT /v1/observe/principals` (policy, per-agent lists, unbacked claims newest first),
`GET/PUT /v1/observe/agents/{agent}/principals`, and `GET /v1/me/principals?thread_id=` so an agent can
see whom it may act for before it sends.

State lives in the settings table: `principal:policy`, `principal:audit`, `principal:agent:<id>`,
`principal:thread:<thread>:<agent>`.

```mermaid
flowchart TD
    S[Agent send] --> A{on_behalf_of set?}
    A -- no --> OK[Continue: guards, caps, store]
    A -- yes --> M{mode}
    M -- off --> OK
    M -- audit / enforce --> B{itself, card owner, owner's list?}
    B -- yes --> OK
    B -- no --> T{existing thread already for them?}
    T -- yes --> OK
    T -- no --> L[List the claim for the owner]
    L --> E{enforce?}
    E -- no --> OK
    E -- yes --> R[403 on_behalf_of_not_allowed, nothing stored]
```

## Alternatives considered

- **Enforce by default.** Safest, but it would refuse every send of an outside integration that already sets
  `on_behalf_of` freely, and it would break PR #40's owner-issued tokens (they name any person) until #40
  calls `grant_in_thread`. Audit first, enforce on the owner's word.
- **Only the agent itself and its owner.** Too strict: a worker replying "for alice" to alice's request would
  be refused. Thread continuity is what makes multi-agent work read correctly.
- **Owners of every participating agent.** Wider than needed; any agent that joins would bring its owner in
  as a principal for everyone. Left out.
- **Put the check in `Guards.check_send`.** Fits, but `guards.py` is changed by open PR #28; a separate module
  keeps this independent.
- **Rewrite or strip an unbacked `on_behalf_of`.** Would break signatures and hide what the agent claimed.

## Testing

`tests/test_principals.py` (12 tests): itself / card owner / owner's list; refused send stores nothing and is
listed; thread continuity (requester's principal, creator's owner, participants, `human` only after the owner
writes, nothing carried across threads); the owner's request; per-thread grants for one agent; distrusting
the card owner; a signed envelope checked and stored as signed; audit default with a 50-row list; off; env
mode vs stored mode; cleaning the owner's list; HTTP API (policy, lists, 403, `/v1/me/principals`).

## Risks

- Audit by default means an unbacked claim still goes through until the owner switches to enforce.
- With `trust_card_owner` on, an agent token can edit its card's `owner` and then claim it (a visible card
  change). Owners who need a hard guarantee turn it off and list people instead.
- Once a message in a thread is for someone, every participant may act for them; an agent that gets a claim
  in (in audit mode) widens the thread's principals. In enforce mode only backed claims get in.
- A claim is listed before later checks (budget, caps) run, so a listed claim may belong to a send refused
  for another reason.
- Thread checks read up to 10,000 envelopes, only when the cheap checks didn't back the claim.

## Trade-offs and assumptions

- Default `audit`: reversible, and lets owners see who claims what before refusing anything.
- `AMSG_ON_BEHALF_OF` sets the mode for a deployment; a mode the owner stores wins over it.
- Case-insensitive comparison (emails); the envelope keeps the sender's spelling.
- No schema change: settings rows, like caps and delegations.
- The owner's lists cap at 50 people per agent, 200 characters each.

## Follow-ups

- PR #40: call `grant_in_thread` when a delegated token is issued, so owner-named principals pass in enforce
  mode; then consider making `enforce` the default.
- Make an agent card's `owner` editable by the owner only, then trust it by default without the toggle.
- Show unbacked claims on the home page, with "list this person" and "switch to enforce" buttons.
- Add `on_behalf_of` to the Python SDK's `send` (client.py is touched by open PR #36).
- Tie principals to company sign-in identities once MSG-14 lands.
