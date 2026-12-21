# OAuth: honour each app's registered grant types

Date: 2026-12-21 · Status: draft PR

## Problem

The messenger is its own OAuth authorization server for remote MCP clients. At registration an app lists the
`grant_types` it will use, but the server ignored that list afterwards:

- `/oauth/token` accepted `grant_type=refresh_token` from any app, including one that registered only
  `authorization_code`. RFC 6749 section 5.2 says the server should answer `unauthorized_client`.
- Every token response carried a refresh token, so an app that asked for short-lived access only still got a
  60-day credential for the agent.
- Registration stored whatever strings it was sent (`client_credentials`, `implicit`, a bare string) and echoed
  them back as if they were granted. A bare string such as `"authorization_code"` even passed the
  "authorization_code is required" check by substring match.

## Change

- `_registered_grants()` turns the registration's `grant_types` into the list to store. Omitted keeps today's
  default (`authorization_code` and `refresh_token`). A value that isn't a list of strings, or a list without
  `authorization_code`, is refused with `invalid_client_metadata`. Unsupported values are dropped and the reply
  lists only what was kept (RFC 7591 section 2 lets the server replace requested metadata).
- `_client_allows()` says whether a stored client may use a grant. A client stored without a list keeps both
  grants; a stored space-separated string is split.
- `/oauth/token` refuses an unknown grant with `unsupported_grant_type`, then a known grant the app didn't
  register with `unauthorized_client`. The refresh check runs before the token is looked up, so a refused
  request doesn't spend (rotate away) a refresh token.
- `_mint_tokens()` saves the access token and adds a refresh token only for apps that registered that grant.
- The home page's "sign-in has expired" check now looks at the access token too, so an app that holds only an
  access token isn't shown as expired while that token is still valid.

## Trade-offs and assumptions

- Omitted `grant_types` still means both grants, not RFC 7591's `authorization_code` only. Connectors that omit it
  keep getting rotating refresh tokens.
- Unsupported grant values are dropped rather than refused, so an app that over-asks still connects. The reply
  tells it what it actually got.
- An app that registered only `authorization_code` and already holds refresh tokens from before this change will
  get `unauthorized_client` on its next refresh and must reconnect. That's what it registered for.

## Not done

- No re-validation of client rows already stored with unsupported values; `_client_allows()` ignores them.
- The authorize endpoint doesn't re-check `authorization_code`, since registration requires it.
