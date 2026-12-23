# Console buttons say why a request failed

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

In the advanced view (`/console`, `viewer.html`), five actions awaited `api()` with no `catch`:

- an agent's **Pause** / **Resume**
- a thread's **Pause thread** / **Resume thread**
- **Send** (a message injected as the human, or the owner's answer when an agent asked for them)
- a shared-memory entry's **Open**
- **Add agent** (loading the form's options)

`api()` throws when the server answers with an error (an expired or rotated observer token, a thread or
agent that no longer exists, a guard refusal of the message). In a click handler that rejection went
nowhere: the owner pressed the button and nothing happened, with the reason only in the browser console.
The same file already had `act()`, which the Approve / Reject / Reassign buttons use and which shows the
error with `alert()`, so the console behaved two different ways for the same kind of failure.

## Change

- Pause / Resume (agent and thread) now go through the existing `act()`: the server's reason is shown and
  the view refreshes either way, like Approve / Reject.
- A new `attempt(run)` runs a request, shows its error the same way and resolves `true` or `false`.
  **Send** clears the draft and refreshes only when the send worked, so a failed send keeps what the
  owner typed. **Open** and **Add agent** use it so a failed load says why and the form stays closed.

## Tests

`tests/test_viewer_action_errors.py` runs the viewer's whole script in Node against a small fake DOM,
presses each button while its request fails, and checks that the owner sees the server's message and that
no promise rejection goes unhandled. It also checks that a failed send keeps the draft and a good send
clears it. The tests skip when `node` isn't on PATH. On main the first test fails (unhandled rejection).

## Trade-offs

- `alert()` matches `act()` and is the least code; an inline error next to each button would be nicer but
  touches far more markup. Left for a later pass over the console's error display.
- Agent Pause / Resume now send a `{}` JSON body (through `act()`); the endpoints take no body, so this
  is ignored by the server.
- Error wording comes from `api()`; a separate open change improves that text (FastAPI `detail`). This
  change doesn't depend on it and works with either.
