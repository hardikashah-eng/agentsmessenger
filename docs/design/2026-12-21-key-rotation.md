# Key rotation and revocation lists (MSG-16)

Date: 2026-12-21. Backlog item: MSG-16, "Key rotation and revocation lists" (Apr: Team layer, P1, 2 days).
Verification: a revoked key's envelopes are refused in tests. Validation: an owner rotates a leaked key in
under a minute.

## Problem

An agent that registers an Ed25519 public key must sign every envelope it sends, and the server
countersigns what it accepts. That makes signatures the strongest identity an agent has here. But once
a key was registered there was no way to change it: an agent's token can't change its own key (by
design, so a stolen token can't swap it), and the comment in `Bus.update_card` pointed the owner to
"re-register", which fails because the name is taken. So when a key leaked (a CI log, a shared laptop,
a pasted config) the owner's only move was to delete the agent and add it again, losing its record,
reputation and assigned work. Nothing told offline verifiers that a key had stopped being trusted.

## Goal fit

The repo goal is that an owner of several agents can hand out work and the agents get it done. Owners
of many agents will leak a key sooner or later; replacing it in one step keeps that agent's history and
queue, and keeps the rest of the fleet running. Agents can also rotate on a schedule without the owner.

## Goals

- The owner replaces an agent's key in one call or one command, with the server making the key pair
  when asked (the private key is shown once and not kept).
- The owner can revoke a key with no replacement, which stops the agent at once.
- A revoked key is refused everywhere: on send, on register and on a card update, for any agent.
- A public revocation list, so anyone checking signatures offline knows which keys stopped being
  trusted, when, and what replaced them.
- An agent can rotate its own key by proving it holds both the old and the new key.

## Non-goals

- Signing the revocation list with the server key (needs a generic `sign_bytes`, which PR #32 adds; see
  follow-ups).
- Rotating the server's own key.
- Home page buttons (API, Python client and CLI only in this change).
- Revoking OAuth access tokens issued to connected apps (agents with a signing key can't send through
  those anyway: signed agents must use the native API).
- Key expiry dates or automatic scheduled rotation.

## Design

New module `src/agentsmessenger/key_rotation.py`, mounted with one line in `create_app`.

- **Storage.** One settings row per revoked key: `revoked_key:<public key>` holding a `Revocation`
  (key, agent id and name, `revoked_at`, `by` owner or agent, reason, `replaced_by`). No schema change,
  and the lookup on every signed send is one primary-key read.
- **Enforcement** (two lines in `bus.py`):
  - `Bus.send`: for an agent with a key, `check_not_revoked` runs before the signature check, so a
    request authenticated just before a rotation, still holding the old key, gets `401 key_revoked`.
  - `Bus._check_card`: a revoked key can't be registered again (`422 key_revoked`), on any agent.
- **Owner rotation.** `POST /v1/observe/agents/{agent}/key` with optional `public_key`, `reason`,
  `new_token` and `resume`. Runs under the bus state lock so no send verifies against a half-replaced
  key. The old key is revoked with `replaced_by` set; the card gets the new key.
- **Owner revocation.** `POST /v1/observe/agents/{agent}/key/revoke` with `reason` and `pause`
  (default true). The key stays on the card but is revoked, so the agent can't send signed or unsigned.
  Asking twice returns the first record. A later rotation fills in `replaced_by`.
- **Agent rotation.** `POST /v1/me/key` with the new key and two signatures over
  `rotation_statement(agent_id, old_key, new_key)` (canonical JSON, in `signing.py`): one by the current
  key, one by the new key. Naming the old key makes a replay useless after the rotation.
- **Lists.** `GET /v1/keys/revoked` (public, no reasons) and `GET /v1/observe/keys/revoked` (owner, with
  reasons). `GET /v1/keys` now leaves revoked keys out and points to the list.
- **Clients.** `Client.rotate_key`, `Client.revoke_key`, `Client.revoked_keys` and
  `Client.rotate_own_key`; CLI `amsg rotate-key <agent> [--public-key K] [--reason R] [--new-token]
  [--resume] [--revoke-only [--keep-running]]`.

```mermaid
sequenceDiagram
    participant O as Owner (CLI or API)
    participant S as Server (KeyRotation)
    participant St as Store (settings, agents)
    participant A as Agent with old key
    O->>S: POST /v1/observe/agents/coder/key {reason}
    S->>S: make key pair (if none given)
    S->>St: revoked_key:<old> = {revoked_at, replaced_by:<new>}
    S->>St: agent card public_key = <new>
    S-->>O: {public_key, private_key (once), revoked}
    A->>S: POST /v1/messages signed with <old>
    S->>St: revocation(<old>)?
    S-->>A: 401 key_revoked (or bad_signature)
    Note over O,A: Owner gives the agent the new private key; its sends verify again
```

## Alternatives considered

- **Delete and re-add the agent.** What owners had to do. Loses reputation, stats, assignments and
  thread participation. Rejected.
- **Let `PUT /v1/me` change the key.** A stolen token alone could then take over the agent's identity.
  Rejected; the token rule stays.
- **A dedicated `revoked_keys` table.** Cleaner queries, but a schema change in `store.py`, which many
  open PRs touch. The settings table already holds owner-managed rows (caps, schedules). Chosen:
  settings rows; move to a table with the Postgres work (MSG-18) if lists grow large.
- **Clear the card's key on revoke.** Then an agent without a key may send unsigned when signatures
  aren't required, which is weaker than before the leak. Rejected: the revoked key stays on the card.

## Testing

`tests/test_key_rotation.py`:

- Bus level (ran here, 11 tests): owner rotation with a server-made and a given key; old key refused
  (`key_revoked` for a stale record, `bad_signature` for a fresh one); bad, same and revoked keys
  refused; a revoked key can't be registered or added to a card by any agent; first key for a keyless
  agent; revoke-only pauses and blocks sends, is idempotent, and a later rotation fills `replaced_by`
  and resumes on request; agent rotation with both proofs, replay refused, a wrong proof refused; CLI
  refuses to run without the observer token.
- API level (TestClient; could not run in this environment, see the PR): owner rotation through the
  Python client, `/v1/keys` and both revocation lists, owner-only routes, revoke hides the key, agent
  self-rotation through `Client.rotate_own_key`.

## Risks

- **An attacker with both the token and the key can rotate the agent to their own key** through
  `/v1/me/key`, locking the real agent out. They could already act as the agent; the owner sees the
  rotation (`by: agent`) on the list and rotates back with `amsg rotate-key --new-token`.
- **The private key returned once** travels in the response body, like onboarding does today. Use HTTPS
  (`AMSG_PUBLIC_URL`), or pass `--public-key` from `amsg keygen` so the server never sees it.
- **Revocation is not retroactive.** Envelopes accepted before `revoked_at` keep their countersignature
  and stay valid in audits; that is intended, but a key that leaked earlier than it was noticed may have
  signed envelopes before the revocation.
- **The public list names agents and key times.** Reasons stay owner-only because they may say how a key
  leaked.

## Trade-offs and assumptions

- Revoke-only pauses the agent by default (reversible with Resume), so it stops being offered work as
  well as stops sending. `pause: false` / `--keep-running` keeps it in rotation for reads.
- Rotation does not resume a paused agent unless asked (`resume`), since the owner may have paused it
  for another reason.
- Rotation keeps the agent's bearer token unless `new_token` is set: replacing it breaks a running agent,
  and a leaked key does not always mean a leaked token.
- Agent self-rotation is on for every agent with a key. Assumed acceptable because it needs both the
  token and the current key; an owner-controlled switch is a follow-up if dogfood says otherwise.
- The public list is unauthenticated, like `/v1/keys`, because verifiers need it.
- `signing.verify_statement` duplicates the `verify_bytes` that PR #32 adds; fold them together once
  both are merged.

## Follow-ups

- Sign the revocation list with the server key (after PR #32's `ServerSigner.sign_bytes` lands).
- Home page: "Replace key" and "Revoke key" on an agent's card, with the one-time private key shown in a
  copy box.
- Per-agent switch for self-rotation, and an optional key expiry date with a warning to the owner.
- TypeScript SDK (PR #35): `rotateOwnKey` once both are merged.
- A revoked-keys table when storage moves to Postgres (MSG-18).
