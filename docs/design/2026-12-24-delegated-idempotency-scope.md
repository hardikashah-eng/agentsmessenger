# Keep a delegated token's idempotency keys inside its thread

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

A delegated token (`amd_...`, MSG-15) is meant to send and read in one thread and nowhere else. But the bus
looks idempotency keys up per sender, across every thread: a repeated key returns the envelope first sent
with it, wherever that was. A delegated send runs as its agent, so on main:

- a helper that sends with a key the agent already used in another thread gets back that other thread's
  envelope (text, payload, artifacts) in the 201 response,
- its own message is silently dropped: nothing reaches the token's thread,
- the token's `uses` and `sent` list count the other thread's envelope as one of its own.

Reproduced at store level: the agent sends `inform` with key `progress-1` in thread B; a token for thread A
sends with the same key; `Delegations.send` returns the thread-B envelope, thread A gets nothing, and the
grant lists the thread-B seq under `sent`.

Keys are easy to collide on: helpers and scripts tend to use simple, deterministic keys (`progress-1`,
`result`), and the agent that hands out tokens uses keys too.

## Fix

`Delegations.send` checks what the bus returned. A send into the token's thread can only create an envelope
in that thread, so an envelope from any other thread is an idempotency replay: the bus sent nothing. The
token then answers `409 idempotency_key_in_use` ("use a new key") instead of returning that envelope, and
records no use. A retry in the token's own thread, and a key the agent used in that same thread, behave as
before.

Checking after the bus call, not before, leaves no window: the bus looks the key up and returns the prior
envelope under its send lock, with nothing stored and nothing counted.

## Trade-offs and assumptions

- **Refuse, not rewrite.** Namespacing the key per thread (or per token) would let the send go through, but
  it changes what the stored key is, and so what the agent's own retries match. Refusing keeps the bus's
  idempotency semantics unchanged and tells the helper exactly what to do (use a new key).
- **The 409 says a key exists elsewhere**, without saying where or what it holds. A helper can learn that
  much about the agent's keys; it can't read anything.
- **Same-thread replays are unchanged.** A token that can't read (`can_read: false`) can still get back an
  envelope its agent sent in the same thread with the same key, as on main. That envelope is in the token's
  own thread, so it is left as a follow-up.
- **Fixed in the delegation layer, not the bus.** Scoping the bus's key lookup to a thread would change
  idempotency for every agent and transport (A2A message ids, schedules, plans); that is a wider decision.

## Tests

`tests/test_delegation_idempotency.py`: the cross-thread key is refused and nothing changes in either
thread (fails on main); retries in the token's thread, a key the agent used in the same thread and a fresh
key all still work.
