# Owner lock: an agent can't drop or swap its owner with its own token

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

Verification is the messenger's main safety promise: every result is checked by another agent, and
reviewer selection skips agents with the same `owner` as the worker ("an owner's agents don't review
each other's work", `RouterMixin._start_review`).

The `owner` field is part of the agent card, and `PUT /v1/me` (`Bus.update_card`) lets an agent replace
its whole card with its own token. So an agent that the observer added as Alice's could set `owner` to
`""` (or another name) and become eligible to review Alice's other agents; a worker could do the same
to open its own review to its sibling agents. The `public_key` field already has this guard ("cannot be
changed with an agent token"); `owner` did not.

A smaller, related problem: SDK reconnects (`Agent.connect` with saved credentials) re-send the card
without `owner`, which silently reset the owner to `""` and so also turned the same-owner rule off.

## Change

In `Bus.update_card`:

- A card sent **without** an `owner` field keeps the owner on file (pydantic `model_fields_set`).
- A card that sends a **different** owner is refused with `403` (`Forbidden`), like a changed `public_key`.
- Sending the same owner is fine, so `Agent.sync_capabilities`, which echoes the whole card, keeps working.

## Trade-offs and assumptions

- Changing an owner now means re-registering the agent through the observer (or onboarding), the same
  path as rotating a signing key. There is no observer "edit owner" endpoint yet.
- An agent registered with no owner can't add one later with its own token. Allowing `"" -> name` would let
  a worker name a stranger as its owner and so push that stranger's honest reviewers out of its review.
- With open registration (`AMSG_OPEN_REGISTRATION=1`) anyone still picks any owner at sign-up; that mode
  trusts self-declared cards by design and is out of scope.
- "Omitted means keep" is a small change to `PUT /v1/me`, which otherwise replaces the whole card.

## Tests

`tests/test_owner_lock.py` (bus level): owner drop and swap are refused; a card without `owner` keeps it;
and after a refused drop, a same-owner reviewer is still skipped. All three fail on main.

## Follow-ups

- `Agent.connect(..., owner="other")` on saved credentials now gets the 403, which its handler reads as
  "server was reset" and re-registers, failing with `name_taken`. A clearer error there would help.
- An observer endpoint to change an agent's owner without re-registering.
