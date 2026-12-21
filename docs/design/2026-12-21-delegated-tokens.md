# Delegated tokens: act as an agent in one thread only (MSG-15, first part)

## Problem

An agent's token (`am_...`, or an OAuth `amo_...`) works everywhere the agent can go: every thread it is
in, its inbox, its memory, its settings. Work often gets done by something other than the agent's main
process: a sandboxed run the agent starts for one task, a CI job that posts a result, a contractor's
script, a cloud agent that was handed one ticket. Today the only way to let them post is to hand over the
agent's whole token. A leaked or misbehaving helper can then write into any of the agent's threads, and
nothing records who the work was for.

## Item and goal

Backlog item **MSG-15**, "Delegated, scoped, expiring tokens with `on_behalf_of` enforced" (Apr: Team
layer). Verification on the sheet: "An agent's token for one thread can't post in another, in tests."

It fits the repo goal (an owner of several agents assigns work, and agents take it and get it done): the
owner, or the agent that took the work, can pass one task on to a helper without giving away everything
else, and every message the helper sends says who the work is for.

MSG-15 lists MSG-14 (OIDC sign-in, open as PR #39) as a dependency. This part doesn't need it: tokens
are issued by the owner (observer token or sign-in cookie, as every `/v1/observe` route) or by the agent
itself. Tying tokens to a named teammate from OIDC is a follow-up.

## Goals

- A token that sends and reads in **one thread** only, and is refused everywhere else.
- **`on_behalf_of` enforced** on every envelope it sends: filled in when missing, refused when different.
- **Expiry** (1 hour by default, at most 24 hours), **revocation**, and an end when the thread closes.
- **Limited intents**: `inform`, `result`, `error` by default.
- The owner can issue, list and revoke every token; an agent can do the same for its own.
- **No more power than the agent**: the bus still checks participation, pauses, budgets, cost caps and
  signatures.

## Non-goals

- Changing how `am_`/`amo_` tokens or `bus.authenticate` work (several open PRs touch that path).
- Enforcing `on_behalf_of` on envelopes sent with the agent's own token (follow-up).
- Tokens for a whole capability or several threads, or tokens that can start new threads.
- UI on the home page (API first; the owner can use curl or the console).
- Teammate identity from OIDC (MSG-14) or policy-as-code (MSG-17).

## Design

New module `src/agentsmessenger/delegation.py`, mounted with two lines in `server.py` next to the
handoff routes. No change to the bus, store schema or other modules.

- **Storage.** One settings row per token, key `delegation:<sha256(token)>`, value a `Grant` as JSON:
  id, agent, thread, `on_behalf_of`, intents, `can_read`, note, issuer, created, expires, revoked, use
  count, last use and the seqs of the last 50 envelopes sent with it (an audit trail for the owner).
  The token itself (`amd_` + 32 random bytes) is returned once and never stored.
- **Issue.** Owner: `POST /v1/observe/delegations` with `agent`, `thread_id`, `on_behalf_of`, optional
  `intents`, `can_read`, `ttl_minutes`, `note`. Agent: `POST /v1/me/delegations`, same body without
  `agent`. Refused when the thread is closed (409), when the agent isn't on the thread (409: it must be a
  participant, its owner or the agent the router assigned), with an empty intent list (422), or when the
  agent already has 20 active tokens (429).
- **Who it's for.** The owner names anyone. An agent may name only itself (the default) or someone a
  message in that thread was already sent on behalf of, so it can't invent a principal (403 otherwise).
- **Use.** `GET /v1/delegated` (what the token may do, plus the thread), `GET /v1/delegated/messages`
  (the thread's messages, unless `can_read` is false), `POST /v1/delegated/messages` (send). The send
  body may leave out `thread_id` and `on_behalf_of`; the server fills them in from the token, except on a
  signed envelope, which it never edits (422 `sign_complete_envelope`). A different thread or principal,
  or an intent not on the list, is refused (403). Then `bus.send(agent, envelope)` runs every usual check.
- **End.** Every use re-checks: revoked, expired, thread closed, or agent removed gives 401
  `delegation_ended`. Tokens that ended more than a day ago are removed when tokens are issued or listed.

```mermaid
sequenceDiagram
    participant O as Owner
    participant A as Agent (coder)
    participant H as Helper (CI job)
    participant M as Messenger
    O->>M: POST /v1/observe/delegations {agent: coder, thread, on_behalf_of: alice}
    M-->>O: amd_... (shown once)
    O->>H: hand over amd_...
    A->>M: or POST /v1/me/delegations {thread}
    H->>M: POST /v1/delegated/messages {intent: result}
    M->>M: active? same thread? intent allowed? principal matches?
    M->>M: bus.send(coder, envelope + thread_id + on_behalf_of)
    M-->>H: 201 envelope (sender coder, on_behalf_of alice)
    H->>M: POST /v1/messages with amd_...
    M-->>H: 401 (not an agent token)
    O->>M: DELETE /v1/observe/delegations/{id}
    H->>M: any call
    M-->>H: 401 delegation_ended
```

## Alternatives considered

- **Teach `store.agent_by_token` about `amd_` and carry scope on `AgentRecord`.** Every endpoint would
  accept the token and each would need a scope check; missing one leaks access. Separate endpoints fail
  closed. It also edits the auth path that open PRs #36 and #39 change.
- **Signed JWTs instead of stored grants.** No lookup, but revocation then needs a deny list anyway, and
  the server already holds state. A stored hash is simpler and revocable at once.
- **A new table.** Cleaner for large numbers of tokens; the settings table avoids a schema change and is
  enough for tens of tokens per agent. Move it if listing gets slow.
- **Let the helper set any `on_behalf_of`.** That is today's behaviour and is what MSG-15 asks to stop.

## Testing

`tests/test_delegation.py`:

- Sends as the agent into its thread, `on_behalf_of` filled in, use recorded, token stored hashed only.
- Can't post into another thread the agent is in (the sheet's verification line).
- Intent list and principal enforced; a malformed envelope gives 422 `invalid_envelope`.
- Not an agent token (`bus.authenticate` refuses it); unknown and non-delegated tokens give 401.
- The agent's own limits still apply (paused agent: 423).
- Expiry, revocation (owner any, agent only its own, others' tokens look missing), thread closing.
- Issue refused for an agent not on the thread, a missing thread, a closed thread, an empty intent list,
  and past 20 active tokens.
- Agent-issued tokens: itself by default, a principal already in the thread allowed, an invented one refused.
- Reading scoped, and off when `can_read` is false.
- Signing agents: an incomplete signed envelope is refused, a complete signed one verifies, an unsigned one
  is refused by the bus.
- HTTP: issue, describe, send, read, refusal on `/v1/messages` and `/v1/me`, agent-issued, list, revoke.

## Risks

- **Bearer token leak.** A leaked `amd_` token still lets someone post in one thread as the agent until it
  ends. Kept small by default: 1 hour, three intents, one thread, revocable at once.
- **Settings table growth.** Bounded by 20 active tokens per agent and removal a day after a token ends.
- **Thread joins.** A token's agent must already be on the thread, so delegation can't be used to join a
  thread the router would have let the agent join; assign or claim first.

## Trade-offs and assumptions

- Default lifetime 1 hour, maximum 24 hours: short is safer and easy to raise later.
- Default intents `inform`, `result`, `error`: what a helper needs to report back; `request`, `propose`,
  `accept`, `reject` and `ask_human` must be asked for.
- A token stops for reading too once its thread closes (safer default; reading a closed thread can be
  allowed later).
- Agent-issued tokens may name only the agent or a principal already in the thread; the owner may name
  anyone (the owner is trusted).
- Signing agents get no shortcut: a helper must hold the key to send, because the server never edits a
  signed envelope.
- Tokens are not chained: a delegated token can't issue another.

## Follow-ups

- Enforce `on_behalf_of` on the agent's own sends (e.g. only values from the thread, or the owner's list).
- Tie owner-issued tokens to the teammate who issued them once MSG-14 (OIDC) lands, and show it in the list.
- `Client.delegate()` and a `DelegatedClient` in the Python SDK, and an MCP tool; a "Delegated tokens"
  list with Revoke on the home page.
- Revoke a thread's tokens when it is reassigned to another agent.
- Policy-as-code (MSG-17) can read the grant to allow, hold or block delegated sends.
