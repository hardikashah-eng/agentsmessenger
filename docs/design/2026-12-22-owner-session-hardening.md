# Owner session: current password to change it, sign-out ends copied cookies

Date: 2026-12-22

## Problem

The owner signs in with a password and gets a stateless, signed cookie that lasts 30 days.
Two gaps on `main`:

1. `POST /v1/session/password` changed the password with only the cookie and the `X-AMSG: 1`
   header. Anyone holding a copied cookie (a shared computer, a leaked browser profile, a
   malicious extension) could set a new password and lock the owner out. Changing the
   password also rotated the cookie secret, so the owner's own cookie died while the
   attacker got a fresh one.
2. `POST /v1/session/logout` only told the browser to delete its cookie. The cookie is not
   tracked anywhere on the server, so a copy of it kept working for the rest of its 30 days.

## Change

- `POST /v1/session/password` now takes `{"current_password", "password"}`. A wrong current
  password gets 403 and counts toward the same per-address wrong-password throttle as
  sign-in (429 once it trips), so the endpoint can't be used to guess the password either.
  `Owner.change_password(current, new)` holds the check so it can be tested without HTTP.
- A new setting, `owner_session_epoch`, is mixed into the key that signs owner cookies.
  `Owner.sign_out_everywhere()` sets it to a new random value, which invalidates every owner
  cookie issued so far. Signing out from the owner's own pages (cookie plus `X-AMSG: 1`)
  calls it. A sign-out without the header only clears the caller's cookie, so another site
  can't sign the owner out of every device.
- The epoch is empty until the first sign-out, so cookies issued before this change stay
  valid; nobody is signed out by the upgrade.
- The settings dialog asks for the current password next to the new one.

## Trade-offs and assumptions

- Signing out is now "sign out everywhere" for the owner. The owner is one person, and the
  cookie carries no per-device id, so ending only one device's cookie would need a server-side
  list of revoked cookies. Ending all of them is simpler and errs on the safe side; the cost
  is signing in again on other devices after a sign-out.
- The epoch is separate from `session_secret` on purpose: other cookies may be signed with
  that secret (the open company sign-in PR signs teammate cookies with it), and an owner
  sign-out shouldn't end those. A password change still rotates `session_secret`, as before.
- The API change to `/v1/session/password` is breaking for any script that called it with
  only `password`. The only caller in the repo is the home page, updated here.

## Follow-ups

- A per-device session id would allow "sign out this device" next to "sign out everywhere".
- The observer token is not rotated by any of this; it stays a separate, long-lived key.
