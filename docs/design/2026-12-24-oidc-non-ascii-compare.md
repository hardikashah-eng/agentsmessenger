# Company sign-in: non-ASCII cookie or nonce is a refusal, not a 500

Date: 2026-12-24 · Status: draft PR

## Problem

`hmac.compare_digest` raises `TypeError` when either `str` argument holds a non-ASCII character. Two checks in
`oidc.py` passed outside strings to it:

- `Members.session` compared the signature part of the `amsg_member` cookie with the expected HMAC. Starlette decodes
  the `Cookie` header as Latin-1, so one byte above 0x7F in that cookie raised `TypeError`. `Members.allows` runs this
  check inside the observer-auth dependency and `/v1/oidc/status` runs it directly, so with company sign-in turned on,
  such a cookie turned a 401 (or a "signed out" status) into a 500 with a traceback.
- `validate_claims` compared the ID token's `nonce` claim with the one this sign-in sent. A claim with a non-ASCII
  character (or a lone surrogate from a `\ud800` JSON escape) raised `TypeError`, which the callback's
  `except OIDCError` doesn't catch, so the sign-in ended in a 500 rather than the "doesn't belong to this sign-in" 400.

Nothing was ever wrongly accepted; the bug is wrong status codes, and anyone could fill the server log with
tracebacks by sending such a cookie.

## Change

- `oidc._same(given, expected)` compares the UTF-8 bytes (`surrogatepass`, so a lone surrogate encodes instead of
  raising) with `hmac.compare_digest`. Equal strings give equal bytes and the encoding is injective, so the answer is
  the same as before for every ASCII value, and "no" for any value that differs.
- `Members.session` and `validate_claims` use it. A non-ASCII cookie is no session; a non-ASCII nonce is
  `OIDCError("the token doesn't belong to this sign-in")`.

## Alternatives considered

- **Refuse non-ASCII before comparing.** Same outcome, but one more branch per call site; comparing bytes covers both
  with one helper.
- **Reuse `owner.same_secret` from the open non-ASCII-credentials PR.** That would make this change depend on that PR
  landing first; a three-line private helper keeps the two independent.

## Testing

`tests/test_oidc_non_ascii.py`: non-ASCII member cookies are no session, a good cookie still works; non-ASCII and
lone-surrogate nonces raise `OIDCError`, an ASCII match still passes; over HTTP (CI only, needs FastAPI) a non-ASCII
member cookie gets 401 on an observer route and `signed_in: false` on `/v1/oidc/status`, and a non-ASCII nonce ends
the callback in 400 with no session cookie.

## Limits

- `Flows.finish` hashes the flow cookie before comparing, so it was already safe.
- `oauth.py` compares `_s256(verifier)` with a stored `code_challenge` that `/authorize` doesn't check for ASCII; a
  client that sends a non-ASCII challenge gets a 500 at its own token exchange. Left out because open PRs edit that
  file.
