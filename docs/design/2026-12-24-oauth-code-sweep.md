# Sweep expired OAuth codes when a new one is issued

Date: 2026-12-24
Status: proposed

## Problem

`Store.oauth_take_code()` is the only place that deletes expired rows from `oauth_codes`. A code is written
every time someone approves the consent page at `POST /oauth/authorize`; if the app never comes back to
`/oauth/token` (the owner closed the tab, the app crashed, or a script loops the form), the row stays until some
other code happens to be exchanged. On a messenger where apps connect rarely, that can be never.

Anyone holding any agent token (`am_...`) can approve the consent form for itself with a client they registered,
so the table can be grown at will, and nothing trims it.

This is a storage problem, not an authentication one: `oauth_take_code()` already rejects a code whose
`expires_at` has passed, and every code is single use.

## Change

`Store.oauth_save_code()` deletes rows with `expires_at < now` in the same transaction as the insert. This is
the pattern `save_pairing()` already uses for connect links. The table now holds only codes issued in the last
`CODE_TTL` (10 minutes), plus the one just written.

## Alternatives considered

- A periodic sweep from the server's tick loop: needs a hook in `server.py` and only helps while the tick runs.
- An index on `expires_at`: not needed once the table holds only the last ten minutes of codes; the schema stays as is.

## Trade-offs

- One extra `DELETE` per consent. Consents are rare and the table is small, so the cost is negligible.
- Expiry is compared as ISO-8601 text, as `oauth_take_code()` and `save_pairing()` already do. All rows are
  written with `isoformat()` of aware UTC datetimes, so the text order matches time order.
- Rate of minting within the ten-minute window is still unbounded; limiting it belongs in `oauth.py`.
