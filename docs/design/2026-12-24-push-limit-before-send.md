# Refuse an over-limit push config before the message is sent

Date: 2026-12-24 · Scope: `src/agentsmessenger/a2a_inbound.py`

## Problem

`message/send` and `message/stream` may carry a `pushNotificationConfig`. The
hub validated the config first, sent the message, and only then registered the
webhook, which is where the per-task (5) and per-server (2,000) limits were
checked. When either limit was reached, the message had already been sent (a
new task created, or a follow-up appended to an existing one) but the caller
got a JSON-RPC error. A client that reads an error as "nothing happened" can
retry and start the same work twice, and a `message/stream` caller never gets
the stream for the task it did start.

## Change

- `_check_push_room` holds the two limit checks. Slots held for sends that are
  still in flight count as taken; replacing one of the caller's own configs
  (same config id) needs no new slot.
- `_send_with_push` checks room and holds a slot under the lock *before* the
  send, then turns the hold into the config under the same lock afterwards. A
  send that fails gives the slot back. Both `message/send` and
  `message/stream` go through it.
- `_set_push(..., held=slot)` skips the limit check for a slot that was held;
  `tasks/pushNotificationConfig/set` still checks as before.

Holds are keyed by the message's `taskId`, or `""` for a new task (which only
counts toward the server-wide limit).

## Trade-offs and assumptions

- A hold for a follow-up that only replaces the caller's own config still
  counts toward the task's limit while the send is in flight, so a concurrent
  new config on that task can be refused a moment early. That is conservative
  and lasts one send.
- A new task's own per-task count isn't held (its id is unknown until the send
  returns); another caller would have to guess the id mid-send to race it.
- Error codes and messages are unchanged (`-32000`, same text).

## Tests

`tests/test_a2a_push_limit_before_send.py`: a full server refuses both methods
with no new task; a full task refuses a follow-up with nothing appended;
replacing one's own config on a full task still sends; a failed send frees its
slot; a send in flight holds its slot so a second one is refused instead of
over-filling. Four of these fail on `main`.
