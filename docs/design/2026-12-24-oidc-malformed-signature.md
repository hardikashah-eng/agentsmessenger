# A malformed ID token signature ends a company sign-in as a refusal, not a 500

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`oidc._b64url_decode` checks that a segment uses only base64url characters, then hands it to
`base64.urlsafe_b64decode`. A segment of 4n+1 characters passes the character check but can't be base64url
at all, and the decoder raises `binascii.Error` (a `ValueError`).

`verify_jws` catches that for the header and payload segments, but decodes the signature segment outside
its `try`. `Provider.check_id_token` and the `/v1/oidc/callback` route catch only `OIDCError`, so an ID token
whose signature segment has an impossible length ended the sign-in in an unhandled exception (HTTP 500)
instead of the "Sign-in failed: malformed token." refusal every other malformed token gets. The flow cookie
wasn't cleared either.

Reproduced on main: `verify_jws(<valid header>.<valid payload>.AAAAA, jwks)` raises `binascii.Error`; so does
a real RS256 token with the last character of its signature cut off.

## Fix

`_b64url_decode` turns a `binascii.Error` from the decoder into `OIDCError("malformed token")`. That covers
every caller in one place and fails closed:

- `verify_jws` header/payload: already mapped to the same message; unchanged.
- `verify_jws` signature: now an `OIDCError`, which the callback answers with a 400 `sign_in_failed`.
- `_rsa_key` / `_ec_key` (JWK numbers): `_verify_one` already treats `OIDCError` and `ValueError` alike as
  "this key doesn't verify"; unchanged.
- `Members.session` (cookie payload): already catches both; unchanged.

## Trade-offs and assumptions

- The fix is in the shared decoder rather than wrapping the one call in `verify_jws`, so a future caller
  can't reintroduce the 500. The cost is that `_b64url_decode` now raises only `OIDCError` for bad input;
  every current caller already handles that.
- Assumes a token with a malformed signature only arrives from a misbehaving provider or a tampered
  connection; the sign-in was already refused in effect (500), so no one who could sign in before is refused now.

## Limits and follow-ups

- `nbf` (not before) isn't checked in `validate_claims`. OpenID Connect doesn't require it in ID tokens,
  so it's left for a separate change.
- `hmac.compare_digest` raises `TypeError` on non-ASCII strings. `Members.session` and
  `Owner.valid_session` compare a cookie value with it, and the ID token's `nonce` claim is compared the
  same way, so a cookie holding a byte above 0x7F may turn a 401 into a 500. Separate change.
