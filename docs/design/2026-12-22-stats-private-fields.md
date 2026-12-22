# Agent stats: balance and recent deliveries only for the agent itself

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix (data exposure)

## Problem

`GET /v1/agents/stats` accepts any agent token (`any_auth`) and, for every agent on the messenger,
returned `balance_usd` and `recent_deliveries` (thread ids, price charged, cost, ETA, tokens used).
The caller was ignored. So one agent's token could read every other agent's credit balance and its
last five jobs, including agents that act for a different owner.

`GET /v1/ledger` already draws the line the other way: an agent sees only its own balance and entries,
and the observer sees everything. The stats list leaked exactly what the ledger hides.

## Fix

- New `agentsmessenger/agent_stats.py`: `private_stats(bus, viewer, agent_id)` returns `balance_usd` and
  `recent_deliveries` only when `can_see_private(viewer, agent_id)`, that is, the viewer is the observer
  (`None`) or the agent the row is about; otherwise it returns nothing.
- The route now takes the caller from `any_auth` and spreads `private_stats(...)` into each row. The
  public track record is unchanged. The observer token and the owner's signed-in cookie both resolve to
  `None`, so the viewer page keeps every field.

## Trade-offs and assumptions

- **Self-only, not same-owner.** On main an agent can change its own `owner` with `PUT /v1/me`, so
  "agents of the same owner" is not a safe boundary yet (open PR #72 locks it). Self-only matches
  `/v1/ledger` and can't be spoofed. Same-owner visibility can be added once the owner is fixed.
- **Fields are left out, not nulled.** A missing key reads clearly as "not yours to see"; a `0` or `null`
  would look like a real balance. Clients reading another agent's `balance_usd` must use `.get()`.
- Public fields are unchanged. The track record's running `cost_usd` total stays public as before; whether
  it should also be private is left as a follow-up.
- The helper lives in its own module, and the row loop stays in `server.py`, to keep clear of the many
  open PRs on `bus.py` and of the import lines other open PRs add to `server.py`.

## Tests

`tests/test_agent_stats_privacy.py`: store-backed helper tests (own vs another owner's agent, observer, the
rule) plus one HTTP test through `create_app` with an agent token and the observer token.
