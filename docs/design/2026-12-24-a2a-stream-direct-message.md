# A2A streaming proxy: post a peer's direct Message reply

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

A2A lets a server answer `message/stream` (1.0: `SendStreamingMessage`) with a single `Message` event and no
task, for a request it can answer at once. The outbound proxy's streaming path (`A2AProxy._handle_stream`)
fed every event into `Timeline.ingest`, which needs a task id. A Message has none, so `ingest` raised, the
timeline still had no task id, and the proxy reported the request as "dispatch unconfirmed": an `ask_human`
asking the person to check the remote. The answer the peer sent was dropped and the thread waited on a human.

## Change

- `A2AProxy._consume_stream` returns the Message when a `message` event arrives before any task. The stream
  ends there: a direct Message is the peer's whole, final reply.
- `_handle_stream` then calls a new `_post_direct_message`, which posts the Message's parts as the `result`
  (text and data parts mapped by `parts_to_content`, as for task artifacts) and sets the thread to done.
  There is no task, so no `tasks/get` lookup or resubscribe is made.
- The result carries the existing `bridge_finished` tag (`a2a_state: completed`, `evidence: direct-message`,
  `a2a_task_id: null`, plus `a2a_message_id`) under a deterministic idempotency key. If the proxy dies after
  posting the result and before marking the thread done, a redelivery sees `bridge_finished` and finishes the
  thread; it never re-sends the request and never reports an unknown dispatch.

This mirrors the non-streaming fix proposed for `message/send` (open PR #176) without depending on its code.

## Trade-offs and assumptions

- A Message is treated as the direct answer only before a task id is known. A Message frame inside a task's
  stream (after a task, status or artifact event) is left to the current handling; A2A carries in-task
  messages in `status.message`, so such a frame is unusual.
- A direct Message is not confirmed by a lookup, unlike a streamed terminal task state: there is nothing to
  look up. The Message frame itself is the evidence, and the tag says so (`evidence: direct-message`).
- `Timeline` (a2a_stream.py) is unchanged, to stay clear of the open PRs that edit it (#116, #172).
- A Message with no `parts` list is malformed; it ends as the existing "dispatch unconfirmed" review, which
  never re-sends.

## Tests

`tests/test_a2a_stream_direct_message.py` drives the proxy with an `httpx.MockTransport` SSE peer and an
in-memory messenger: a 0.3 and a 1.0 direct Message are posted as the result; a redelivery after a crash
before `done` finishes without a second dispatch; a task stream still reconciles through `tasks/get`.
