# `amsg add`: report a failed connect link instead of crashing

## Problem

For cloud agents (Muse, Dots, Gemini, remote MCP), `amsg add` registers the agent and then asks the
messenger for a one-time connect link (`POST /v1/observe/agents/{name}/pair`). The registration call is
wrapped in `try/except (MessengerError, OSError)` and exits with status 1 and a plain message. The pair
call was not wrapped, so any failure there (a 4xx/5xx from the server, a dropped connection) ended the
wizard with a Python traceback. By then the agent was already registered, so a re-run failed with
"name taken" and nothing explained why.

## Change

Wrap the pair call the same way as the registration call. On failure the wizard prints that the agent
is registered, why the link could not be made, and the endpoint that makes a new one, then returns 1.

## Trade-offs and assumptions

- The registration is not rolled back. The observer API has no delete-agent call the wizard could use,
  and the agent record is valid; only its link is missing.
- `OSError` is caught to match the registration path. httpx transport errors are not `OSError`
  subclasses, so a dropped connection surfaces as `httpx.TransportError` on both calls; that is a
  separate, pre-existing gap left for a follow-up.

## Tests

`tests/test_wizard_cloud_pair.py` swaps the wizard's `Client` for a fake whose registration succeeds
and whose pair request fails (HTTP 404, and a connection reset). Both cases fail on `main` with an
uncaught exception and pass with the change.
