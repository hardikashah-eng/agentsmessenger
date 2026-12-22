# A stopped messenger gives a clear error, not a traceback

Date: 2026-12-22. Status: proposed.

## Problem

`amsg add` (`wizard.run_add`) and its name check (`wizard._quick`) catch `OSError` to mean
"the messenger can't be reached" and print "Is `amsg serve` running?". The SDK client talks
through httpx, and httpx's connection errors (`ConnectError`, `ReadError`, `ConnectTimeout`, ...)
derive from `httpx.TransportError` → `httpx.HTTPError` → `Exception`. None of them is an
`OSError`. So with the server down, `amsg add` printed a traceback, and `amsg add <name>` crashed
in the name check that was meant to skip quietly. `amsg register` and `amsg a2a-proxy` caught only
`MessengerError` and crashed too.

## Decision

Translate httpx transport errors once, in the SDK client, into a new `MessengerUnreachable`:

```python
class MessengerUnreachable(httpx.TransportError, ConnectionError): ...
```

- `Client._req` and `Client.events` (including a stream that drops mid-way) run under one
  context manager, `_reaching()`, that raises `MessengerUnreachable(...) from` the httpx error.
- It is a `ConnectionError`, so every existing `except OSError` (wizard) now works as written.
- It is still an `httpx.TransportError`, so code that already catches httpx's errors keeps working:
  the A2A proxy's `except httpx.HTTPError` interruption path, and open work that retries on
  `httpx.TransportError`.
- It is deliberately **not** a `MessengerError`. Callers treat `MessengerError` as "the server
  answered no": `Agent.connect` re-registers on it, `_run` treats it as "someone else claimed
  this", the A2A proxy returns quietly. A network blip must not trigger any of those.
- `amsg register` and `amsg a2a-proxy` also catch `OSError` and print one line.

## Trade-offs and alternatives

- A `MessengerError` subclass (status 0) was simpler to catch, but would silently change the
  meaning of every existing `except MessengerError` (re-registration on an outage, dropped claims).
- Catching `httpx.TransportError` in each caller would work, but every new caller would have to
  remember it; the client is the one place that knows it uses httpx.
- Read and connect timeouts are folded in too: to a caller they mean the same thing ("no answer
  from the messenger"). Code that caught a specific `httpx.ReadTimeout` from the SDK now sees
  `MessengerUnreachable`; the original is its `__cause__`. Nothing in this repo did that.
- The new error's `.request` (from httpx) is not set; use `__cause__.request` if needed.
- The in-process MCP client (`remote_mcp.LocalClient`) overrides `_req` with ASGI transport and
  is unchanged: there is no network to lose.
