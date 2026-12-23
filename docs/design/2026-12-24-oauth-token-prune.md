# Prune expired OAuth tokens and index oauth_tokens by agent

## Problem

`oauth_tokens` only loses rows when a refresh token is used (`oauth_take_refresh`) or a token is
revoked (`oauth_revoke`). Every refresh issues a new access token with a 24-hour life, so a
connected app that stays signed in for a year leaves about 365 dead access rows per agent, and a
refresh token the app never uses stays forever. The table also had no index besides its primary
key (`token_hash`), so `oauth_status()`, which runs for every agent on every home-page check, read
the whole table each time (`EXPLAIN QUERY PLAN`: `SCAN oauth_tokens` plus a temp B-tree for the
`GROUP BY`).

## Change

- `oauth_save_token()` now deletes, in the same transaction as the insert, the expired rows of the
  same agent and kind, except the newest row of that agent and kind.
- The schema gets `CREATE INDEX IF NOT EXISTS ix_oauth_tokens_agent ON oauth_tokens(agent_id, kind, expires_at)`.
  The schema runs on every `Store()` start, so existing databases get the index on their next start.
  With it the status query is `SEARCH ... USING COVERING INDEX`.

## Why keep the newest row

`oauth_status()["ever"]` is true when any row exists for the agent. `home.py` uses it to tell
"hasn't signed in yet" apart from "sign-in has expired", and `oauth.py` uses it to pick the agent
still waiting for its first sign-in. Deleting every expired row would turn an expired sign-in back
into "never signed in". Keeping the newest row per (agent, kind) keeps both `ever` and the
`MAX(expires_at)` the status reads, so `oauth_status()` returns exactly what it did before.

## Trade-offs and assumptions

- Pruning happens only when a token is saved for that agent. An agent whose app stopped refreshing
  keeps its (at most a few) old rows until it signs in again; that is bounded, and a global sweep
  would need a scheduler hook this change avoids.
- Expiry is compared as ISO-8601 text, the same way `oauth_status()` already does; every row is
  written with `datetime.isoformat()` of an aware UTC time, so the text order is the time order.
- The prune is scoped per (agent, kind) across all clients: an expired token is useless whichever
  app holds it, and `oauth_status()` does not look at the client.
- The composite index is a little larger than one on `agent_id` alone, but it also serves the
  prune's subquery and makes the status query index-only. The table stays small.
- The index name is new; nothing else creates an index on this table.
