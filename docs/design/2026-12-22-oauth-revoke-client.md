# OAuth: an app may revoke only its own tokens

Date: 2026-12-22 · Status: draft PR

## Problem

`POST /oauth/revoke` checked that the caller was a registered app, then deleted whatever token it was sent,
whichever app the token was issued to. Registration is open (dynamic client registration), and public clients
authenticate with their `client_id` alone, so any app could revoke another app's access or refresh tokens and sign
that app's agent out.

RFC 7009 section 2.1: the server "first validates the client credentials (in case of a confidential client) and then
verifies whether the token was issued to the client making the revocation request. If this validation fails, the
request is refused and the client is informed of the error by the authorization server". The refresh grant already
works this way: `oauth_take_refresh` only matches tokens issued to the calling app.

## Change

- `Store.oauth_revoke(token, client_id)` deletes the token only when it was issued to `client_id`. It returns False,
  deleting nothing, when the token belongs to another app, and True otherwise. An unknown token counts as done.
- `/oauth/revoke` answers `400 unauthorized_client` for another app's token, and `200` as before for the app's own
  token or for a token the server doesn't know (RFC 7009 section 2.2: invalid tokens don't cause an error).

## Trade-offs and assumptions

- Error code: RFC 7009 says to refuse but names no code for this case. `unauthorized_client` (RFC 6749 section 5.2)
  is what Keycloak returns for "unmatching clients". The 400 tells the caller the token exists, but only a caller that
  already holds the token can learn that, so nothing new leaks.
- A public client is still identified by its `client_id` alone, so whoever knows an app's `client_id` and holds one of
  its tokens can revoke that token. That's what RFC 7009 allows for public clients; the token itself is the proof.
- `oauth_revoke` changes signature. No other caller exists on main.

## Not done

- Revoking a refresh token doesn't also revoke the access tokens issued with it (RFC 7009 section 2.1 says the
  server SHOULD). The token table has no grant id to tie them together; a follow-up could add one.
- Re-pairing an agent (`/v1/pair`) rotates its `am_` token but leaves OAuth tokens that were minted with the old
  token working. Whether pairing should sign connected apps out is a product decision, left for a separate change.
