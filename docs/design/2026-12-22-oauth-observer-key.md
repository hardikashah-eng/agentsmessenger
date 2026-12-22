# OAuth consent: the observer token never counts as a wrong password

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

The OAuth consent page (`POST /oauth/authorize`) takes the owner's password, the observer token, or an
agent's own token in one box. It tried the box as a password unless the value started with `am_` or `obs_`,
and only afterwards checked whether it was the observer token.

The generated observer token starts with `obs_`, but an operator can choose it with `AMSG_OBSERVER_TOKEN`, and
the cloud-agents guide (docs/cloud-agents.md) says to set it to "a long random value". Such a token has no `obs_` prefix, so each
time the owner used it on the consent page:

1. it was checked as a password, failed, and was recorded as a wrong password for the caller's address;
2. it then matched the observer token and the app was connected.

After ten uses in 15 minutes (connecting a few apps, or an app that re-authorizes), the address was
throttled: the consent page refused the valid observer token ("Too many wrong passwords"), and
`POST /v1/session/login`, which shares the same counter, refused the owner's correct password with 429.

## Fix

`read_owner_key(owner, key, who, is_observer)` in `oauth.py` decides what the box holds, in this order:

1. the observer token: the owner (never counted, never throttled);
2. empty, `am_...` or `obs_...`: not a password guess;
3. throttled address: refused;
4. the password: the owner; otherwise a counted wrong password.

`authorize_submit` calls it when the owner has no session cookie. Everything else on the page is unchanged.

## Trade-offs and assumptions

- The observer token is accepted even from a throttled address. It is a long secret compared in constant
  time; the throttle exists to slow password guessing, and a valid token is not a guess.
- Wrong observer-token guesses without the `obs_` prefix still count toward the throttle, as before, because
  they are indistinguishable from wrong passwords.
- No change to `owner.py`, so it composes with the open overall-throttle and session-hardening PRs.

## Tests

`tests/test_oauth_observer_key.py`: unit tests of `read_owner_key` against a real `Owner`, and an HTTP test
that connects an app twelve times with a chosen observer token and then signs in with the password.
