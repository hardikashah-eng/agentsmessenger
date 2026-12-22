# `amsg a2a-proxy`: an unreadable remote agent card gives one error line, not a traceback

Date: 2026-12-22. Status: proposed.

## Problem

`amsg a2a-proxy <remote>` first reads the remote agent's card (`A2AClient.card()`), then registers
the proxy on the messenger inside a `try` block. The card read sat before that block, so when the
remote A2A agent was down, had no card at its well-known paths, or answered with a page that isn't
JSON, the command crashed with a traceback (`httpx.ConnectError`, `RuntimeError: no agent card ...`
or `json.JSONDecodeError`). That is the most common first-run mistake (a wrong URL or the remote
not started yet), and it is the operator's error, not a bug to report.

## Decision

Wrap only the card read in its own `try` in `cli.py`, catching:

- `httpx.HTTPError`: connection refused, DNS failure, timeouts (every httpx transport error);
- `RuntimeError`: `card()` found no card at any of the well-known paths;
- `ValueError`: a 200 answer whose body isn't JSON (`json.JSONDecodeError` is a `ValueError`).

It prints `error reading the remote agent's card from <remote>: <Type>: <message>` and exits 1,
before anything is registered on the messenger.

## Trade-offs and alternatives

- Handled in the CLI rather than by changing `A2AClient.card()` to raise one error type: other callers
  of `card()` (and open work on `a2a.py`) keep their current behaviour, and the change stays on lines no
  open PR edits. The messenger-side errors (`register`, `me()`) are left to the open transport-errors work.
- The three caught types are broad on purpose: none of them can come from a bug in the proxy itself at
  that point, only from what the remote answered.
- Not covered: a card that is valid JSON but not an object (for example a list) still fails inside
  `card()` with `AttributeError`; that needs a type check in `a2a.py` and is left as a follow-up.
