# Notification outbox reads need admin under company sign-in

Date: 2026-12-24. Status: proposed. Touches `oidc.ADMIN_READS`.

## Problem

With company sign-in on (`AMSG_OIDC_ISSUER` and `AMSG_OIDC_CLIENT_ID` set), every GET is open to the
viewer role except the paths in `oidc.ADMIN_READS`. That set held only
`GET /v1/observe/notifications/settings`, kept for admins because it holds where the owner's notifications
go (the `email` field). But `GET /v1/observe/notifications/outbox` returns the queued messages, and each
e-mail entry carries the same address twice: in `to` and in the `To:` header of `message`. So a viewer
(or approver) could read from the outbox exactly what the settings route refuses them.

Reproduced on main: a viewer cookie gets 403 on `/settings` and passes `Members.allows` on `/outbox`.

## Change

Add `/v1/observe/notifications/outbox` to `ADMIN_READS`, next to the settings. The module docstring and
the roles table in `2026-12-21-oidc-sign-in.md` say so.

Who loses access: members signed in through OIDC with the **viewer** or **approver** role can no longer
GET or HEAD the outbox (403). Admin members, the owner's own sign-in cookie and the observer token are
unchanged. Nothing in the home page or viewer page reads the outbox, so no screen changes for viewers.

## Trade-offs and assumptions

- The outbox also shows the digest text (counts, agent questions and results). Viewers can already read
  those on the threads themselves, so they lose no work information, only this copy of it.
- Redacting `to` and the `To:` header for viewers instead would keep the route open but needs a second
  response shape and a parser for the stored MIME text; hiding the whole route matches how the settings are
  treated and keeps "addresses are admin-only" in one list.
- Exact path match, as for the settings. A trailing-slash variant is redirected by FastAPI and checked again.

## Tests

`tests/test_oidc_outbox_admin_only.py`: `required_role` for GET/HEAD on the outbox; `Members.allows`
refuses viewer and approver with 403 and lets an admin through; a route test seeds the outbox with the
owner's address and checks the owner and an admin see it while a viewer and an approver get 403 without it.
The unit tests fail on main.
