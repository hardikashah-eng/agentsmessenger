# Company sign-in (OpenID Connect) with viewer, approver and admin roles

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-14 "OIDC sign-in with viewer, approver and admin roles" (P0, Apr: Team layer)

## Problem

The messenger has one human key: the owner's password (or the observer token behind it). Everyone who can
sign in can do everything: add agents, set caps, see the observer token, approve payments. That's fine for
one person, but an owner who runs agents for a team can't let a teammate watch the work, or let a lead approve
results, without handing over the whole messenger. And sharing one password means nobody knows who did what.

## Backlog item and goal

MSG-14. Verification: role tests, a viewer can't approve. Validation: a 3-person team signs in with their
company accounts.

It serves the messenger's goal (an owner of many agents hands out work; agents take it and get it done) by
letting the people around the owner take their part of the human loop: leads approve results and answer
agents' questions from their own company sign-in, while the owner keeps setting up the work. MSG-15
(delegated tokens), MSG-21 (team docs) and MSG-22 (1.0 team pilot) build on it.

## Goals

- Sign in with any OpenID Connect provider (Okta, Google Workspace, Microsoft Entra ID, Keycloak, Auth0, ...),
  set up with environment variables only, using only declared dependencies (httpx, cryptography).
- Three roles: **viewer** reads, **approver** also decides on running work, **admin** does what the owner's
  sign-in does, minus the owner's secrets.
- Roles from e-mail addresses, e-mail domains or the provider's groups.
- Unknown people get nothing. New routes are admin-only until someone decides otherwise.
- The owner's password, the observer token and agent tokens work exactly as before. Off unless configured.

## Non-goals (this PR)

- Attributing each human action to the member who took it (verdicts still record "human"). Follow-up below.
- Delegated or scoped tokens for agents acting for a member (MSG-15), or policy as code (MSG-17).
- Hiding controls in the home page by role (the server refuses them with a clear 403).
- Encrypted ID tokens, front- or back-channel logout, `acr`/`auth_time` checks, multi-replica flow storage.

## Design

New module `src/agentsmessenger/oidc.py`, mounted with one line in `create_app`; the three human auth
checks in `server.py` (`observer_auth`, `any_auth`, the observer SSE stream) also accept a member whose role
allows the request. The home page shows "Sign in with your company account" when it's set up.

```mermaid
sequenceDiagram
    participant B as Browser
    participant M as Messenger
    participant P as OpenID provider
    B->>M: GET /v1/oidc/login
    M->>P: GET {issuer}/.well-known/openid-configuration (cached 1 h)
    M-->>B: 302 to authorization_endpoint (code, S256 challenge, state, nonce) + flow cookie
    B->>P: sign in with the company account
    P-->>B: 302 /v1/oidc/callback?code&state
    B->>M: GET /v1/oidc/callback (flow cookie)
    M->>M: state known, unused, < 10 min, bound to this browser's flow cookie
    M->>P: POST token_endpoint (code, code_verifier, client auth)
    P-->>M: id_token
    M->>P: GET jwks_uri (cached 1 h; refetched once on an unknown key id)
    M->>M: verify signature (RS256/ES256), iss, aud, azp, exp, iat, nonce, sub
    M->>M: role from e-mail (verified only) / domain / groups; none = refused (403)
    M-->>B: 302 / + amsg_member cookie (HMAC-signed, 12 h)
    B->>M: any /v1/observe/... request
    M->>M: cookie valid, role recomputed from current settings, role >= required_role(method, path)
```

**Settings.** `AMSG_OIDC_ISSUER`, `AMSG_OIDC_CLIENT_ID` (both needed to turn it on),
`AMSG_OIDC_CLIENT_SECRET` (optional), `AMSG_OIDC_ADMINS`, `AMSG_OIDC_APPROVERS`, `AMSG_OIDC_VIEWERS`
(comma lists of `name@company.com`, `@company.com`, `group:<name>`), `AMSG_OIDC_GROUPS_CLAIM` (default
`groups`), `AMSG_OIDC_SCOPES` (default `openid email profile`; add the provider's groups scope if it needs
one), `AMSG_OIDC_SESSION_HOURS` (default 12). The redirect URI to register at the provider is
`{AMSG_PUBLIC_URL}/v1/oidc/callback`.

**Roles.** `required_role(method, path)`:

| Request | Least role |
| --- | --- |
| GET/HEAD/OPTIONS, except below | viewer |
| GET `/v1/observe/notifications/settings` (may hold webhook addresses) | admin |
| GET `/v1/observe/notifications/outbox` (each message's `to` is the owner's notification e-mail) | admin |
| POST `/v1/observe/threads/{id}/verdict`, `/signoff`, `/messages`, `/pause` | approver |
| everything else that changes something (tasks, agents, caps, schedules, resume, deletes, settings, previews) | admin |

The owner-only endpoints (`/v1/session/api-key`, `/v1/session/password`, the OAuth consent page) look at
the owner's cookie only, so no member, admin included, can read the observer token or change the password.

**Sessions.** The member cookie holds the subject, the e-mail if the provider marked it verified, the
display name, and only those groups that the role rules mention (keeps the cookie small), signed with HMAC
under the same `session_secret` as the owner's cookie. The role isn't stored: it's worked out on every
request from the current settings, so taking someone off a list takes effect at the next restart. Changing
the owner's password rotates `session_secret`, which signs every member out too. State-changing requests
that rely on the cookie need `X-AMSG: 1`, the same CSRF rule as the owner's cookie.

**ID token checks** (OpenID Connect Core 1.0, 3.1.3.7): issuer identical to the configured one (and the
discovery document's issuer identical too, Discovery 1.0 4.3); `aud` contains the client id and no other
audience; `azp`, if present, is the client id; `exp` in the future and `iat` within the 10-minute flow (60 s
leeway each); `nonce` equals the one sent; `sub` present. The signature is checked even though the token
came straight from the token endpoint over TLS (3.1.3.7 step 6 allows skipping it; we don't). Accepted
algorithms are RS256 (RSA keys of 2048 bits or more) and ES256 (P-256, 64-octet R‖S signature, RFC 7518
3.4); `none`, HMAC and anything with `crit` are refused. Verification uses `cryptography`, already a
dependency, so no JWT library is added.

**Client authentication** at the token endpoint: `client_secret_basic` (form-encoded id and secret, RFC
6749 2.3.1) when there's a secret and the provider supports it or lists nothing (the default), else
`client_secret_post`; with no secret, a public client with PKCE alone.

## Alternatives considered

- **A JWT/OIDC library (Authlib, PyJWT, python-jose).** Less code, but a new dependency for ~150 lines of
  checks, and the brief was to use what's declared. The verifier is a small, tested function; swapping in a
  library later changes one call.
- **Roles from a table in the database, edited in the home page.** Nicer for a non-technical owner, but
  needs a UI and an audit trail; environment lists are reviewable and match how the other settings work.
  Follow-up.
- **Mapping members onto the owner's cookie** (one cookie, role inside). Simpler wiring, but then the
  owner-only endpoints would need role checks too, and a bug there would hand out the observer token.
- **Trusting the token endpoint's TLS instead of checking signatures.** Allowed by the spec for this flow,
  but checking costs one cached key fetch and protects against a misconfigured token endpoint URL.

## Testing

`tests/test_oidc.py`:

- ID tokens: RS256 and ES256 verify; a changed payload, a foreign key, a 1024-bit key, `none`, HS256,
  RS512, `crit` and malformed tokens are refused; an unknown key id refetches the keys once (rotation).
- Claims: wrong issuer, audience, extra audience, azp, expired, future or stale `iat`, nonce mismatch,
  empty `sub` are each refused; a good token passes.
- Discovery: a different issuer (even a trailing slash) and http endpoints are refused; localhost http is
  allowed for development.
- Roles: highest role wins, domain matching can't be fooled by `@acme.com.evil.example`, unverified e-mail
  doesn't count, only rule groups are kept; the route table above.
- Sessions and flows: round trip, tampering, expiry, role follows current settings, secret rotation signs
  out; a flow is single-use and bound to the browser that started it.
- Provider: PKCE S256 (checked against RFC 7636 appendix B), Basic auth with form-encoding, `client_secret_post`.
- API (TestClient with a fake provider): a viewer reads but can't pause or read notification settings or the
  observer token; an approver pauses a thread but can't change sign-off settings or resume; no `X-AMSG`
  header means 401; an admin changes settings and signs out; a stranger gets 403; a token for another
  audience, a callback from another browser and a provider error are refused; off by default.

What couldn't run here: the API tests (fastapi and httpx aren't installed in this sandbox; the pure tests
ran with import-only stubs) and pylint. CI runs both.

## Risks and threat model

| Threat | Mitigation |
| --- | --- |
| Login CSRF / session swap (attacker's code in victim's browser) | `state` is single-use and bound to an HttpOnly flow cookie set when the browser started the sign-in |
| Code interception | PKCE S256; the code is useless without the verifier, kept server-side |
| ID token replay or substitution | nonce check, audience and azp checks, short `iat` window |
| Forged tokens | signature with the issuer's published keys; no `none`/HMAC; RSA ≥ 2048 |
| Wrong provider (`issuer` mix-up) | discovery issuer and token `iss` must equal the configured issuer exactly |
| E-mail spoofing at a lax provider | e-mail rules count only with `email_verified: true`; groups are an alternative |
| Over-broad access by default | anyone matching no rule is refused; unlisted routes need admin |
| Cross-site requests with the cookie | SameSite=Lax plus the `X-AMSG: 1` header on state-changing requests |
| Member reading the observer token | owner-only endpoints don't accept the member cookie |
| Host header injection changing `redirect_uri` | the provider only redirects to registered URIs; set `AMSG_PUBLIC_URL` in production |
| Removed member keeps a session | role is recomputed every request (restart after editing the lists); password change signs everyone out |

Residual: sign-ins in progress live in process memory, so with several replicas a sign-in must come back to
the same one (sticky sessions) or fail with "start again". The messenger runs as one process today.

## Trade-offs and assumptions

- **Defaults chosen (safer, reversible):** off unless configured; no role for anyone unmatched; admin needed
  for any route not listed; approver gets pause but not resume (resuming restarts spending); notification
  settings admin-only; members never see the observer token; 12-hour sessions; signatures always checked;
  multi-audience tokens refused.
- **Assumption:** providers put the user's groups in the ID token under one claim (`groups` by default); for
  Entra ID with many groups (overage) the groups claim may be missing, so use e-mail or domain rules there.
- **Assumption:** one messenger process (see residual risk).
- **Trade-off:** roles in environment variables need a restart to change; simpler and reviewable now, a UI
  table later.
- **Trade-off:** human actions by members are logged (`agentsmessenger.oidc` logger, who, role, method,
  path) but not yet written onto envelopes; the thread still shows "human".

## Follow-ups

1. Record the member (e-mail, role) on human envelopes and verdicts, so a thread shows who approved (pairs
   with MSG-27 signed approval records).
2. Home page: hide controls a member's role can't use; show who's signed in.
3. Role table in the database, editable by admins, with an audit log.
4. Flow state in the store, for more than one replica.
5. Back-channel logout and `max_age`/`auth_time` for providers that need re-authentication.
6. MSG-15: delegated, scoped tokens on behalf of a member.
