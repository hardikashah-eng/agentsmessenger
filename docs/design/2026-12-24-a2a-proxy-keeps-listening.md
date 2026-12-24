# A2A proxy: a messenger error on one request no longer stops the proxy

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`A2AProxy.run` hands `A2AProxy.handle` to `Client.listen`. `listen` stops at the first exception a
handler raises, so the handler has to keep its own errors in. `handle` says as much ("report, don't
crash the proxy") and catches errors from the remote peer, but several messenger calls sit outside
its guards:

- the thread read and `me()` at the top of `handle`, before anything is claimed;
- `_previous_tags` catches `MessengerError` and `ValueError`, not a dropped connection;
- the `set_state` that settles a thread whose bridge already finished;
- `_report_interruption`, which runs inside an `except` and catches only `MessengerError`.

A 503 from the messenger, or a refused connection while it restarts, on any one of these calls ended
`listen`, and with it the proxy, for every thread. `amsg a2a-proxy` then exits and serves nothing until
someone restarts it. The Python `Agent` (it runs handlers in a pool) and the TypeScript `Agent` (it
catches each dispatch) already keep going after a failed handler; the proxy was the outlier.

## Change

- `run` now passes `_serve` to `listen`. `_serve` calls `handle` and catches `MessengerError` and
  `httpx.HTTPError` only: it logs one warning on the `agentsmessenger.a2a` logger (message seq, thread,
  error type and text) and returns, so `listen` goes on to the next delivery.
- `handle` itself is unchanged, so code and tests that call it directly see the same behaviour.
- `Client.listen` is unchanged. Whether `listen` should catch handler errors is a wider SDK choice;
  open PR #88 (listen resume) keeps handler errors raising on purpose, and this change doesn't touch it.

## Trade-offs and assumptions

- Only messenger and HTTP errors are caught. A `KeyError` or other bug still ends the loop, so it shows
  up instead of being logged away. `KeyboardInterrupt` and other `BaseException`s are not caught.
- The skipped request isn't retried by this process: `listen` has moved its cursor past it. If the
  proxy hadn't claimed the thread yet, the router's pickup window offers the work again; a restarted
  proxy replays its inbox from cursor 0. Retrying in place would block every other thread behind it.
- The warning includes the error's text. It stays in the proxy's own log; nothing is posted to the
  thread, since the messenger was the thing that failed.
- `import logging` sits after `import uuid` rather than in alphabetical order, to stay clear of an
  open PR that adds an import between `asyncio` and `time`.

## Tests

`tests/test_a2a_proxy_keeps_listening.py` drives the real `Client.listen` over an httpx
`MockTransport`: with the thread read for one request failing (a refused connection, then a 503), the
next request on another thread still gets its result and `listen` reaches its next stream. A delivery
with no `thread_id` still raises `KeyError` out of `run`.
