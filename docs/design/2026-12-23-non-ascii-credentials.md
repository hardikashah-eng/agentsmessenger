# Non-ASCII credentials get 401, not a server error

Date: 2026-12-23 · Status: draft PR

## Problem

`hmac.compare_digest` raises `TypeError` when either `str` argument has a non-ASCII character. Three credential checks passed
caller-supplied strings to it directly:

- `is_observer` in `server.py`: the bearer token from the `Authorization` header (raw header bytes are decoded as Latin-1)
  and the `?token=` query parameter on the stream endpoints. Every agent, observer and shared endpoint calls it first.
- `Owner.valid_session` in `owner.py`: the signature part of the `amsg_session` cookie, checked on every request that has
  no `Authorization` header.
- `Owner.can_set_up` in `owner.py`: the setup code sent to `/v1/session/setup`.

So a request with a stray non-ASCII byte in its token or cookie (a bad copy-paste, a mangled header, or anyone probing
the server) got a 500 and a traceback in the log instead of 401. No credential was accepted that shouldn't be; the bug is
wrong answers and noisy logs.

## Change

- `owner.same_secret(given, expected)`: compares the UTF-8 bytes with `hmac.compare_digest`, still in constant time, and
  answers `False` for a missing or empty value. `valid_session` and `can_set_up` use it.
- `is_observer` compares the UTF-8 bytes of the token and the observer token. It stays inline so the import lines that
  other open PRs edit are untouched.

## Alternatives considered

- **Reject non-ASCII early with a 400.** Needs a check at every entry point (headers, query, cookies, OAuth forms), and
  a wrong credential is a 401 anyway.
- **`secrets.compare_digest`.** The same function as `hmac.compare_digest`, with the same `TypeError`.

## Testing

`tests/test_non_ascii_credentials.py`: `same_secret` on ASCII, non-ASCII and empty values; a session cookie with a
non-ASCII signature; setup codes past the open window (non-ASCII refused, the observer token and a non-ASCII
`AMSG_SETUP_CODE` accepted); and over HTTP, a non-ASCII bearer token on observer, agent and shared endpoints, a
non-ASCII `?token=` on the observer stream and a non-ASCII session cookie all answer 401, while the real observer token
still answers 200.

## Limits

- `oauth.py` compares a PKCE verifier hash with the stored `code_challenge` the same way; a non-ASCII challenge would
  fail there at token exchange. Left for a follow-up, since that file is being changed elsewhere.
