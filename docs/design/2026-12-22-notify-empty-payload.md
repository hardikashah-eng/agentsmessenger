# Notifications: no "{}" for a question with no text

Date: 2026-12-22

## Problem

`Notifier._item` builds the quoted preview of what an agent wrote as
`env.text or json.dumps(env.payload)`. An `ask_human` (or `result`) envelope with no text and an
empty payload therefore previewed as the literal string `{}`. Because `render_email` only checks
that the preview is non-empty, the owner's digest email read
`Question, as the agent wrote it: {}`, which says nothing and looks broken.

## Change

The payload JSON is used only when the payload is non-empty. With neither text nor payload the
preview is empty, and the email already omits the "as the agent wrote it" line in that case, so the
digest shows just "<agent> asks about "<subject>"" (or the result line). Push payloads are unchanged:
they never carried the preview.

## Trade-offs

- An empty preview rather than a placeholder such as "(no text)": the existing email template
  already handles an empty preview, and a placeholder would read as if the agent had written it.
- Payload JSON is still shown as before when there is something in it; making that friendlier is
  out of scope.

## Tests

`tests/test_notify_empty_payload.py` (bus/store level, no HTTP): an empty payload yields an empty
preview and no `{}` or quoted line in the email; a non-empty payload is still shown.
