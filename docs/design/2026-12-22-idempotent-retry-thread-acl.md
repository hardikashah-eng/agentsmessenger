# A reused idempotency key can't skip a thread's participant check

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`Bus.send` looked up the sender's idempotency key before anything else and returned the earlier envelope when
it found one. The check that the sender may post in the thread it names (a participant, or an agent that may
join an unclaimed capability thread) came after that lookup, so a retry with a known key never reached it.

On its own that only answered "201" where it should have answered "403". The A2A bridge turned it into a leak.
`message/send` with a `taskId` calls `bus.send` into that thread and then returns the whole thread as an A2A
task: its history (every message's text and data) and its results. Any agent with a token could:

1. send any message with `messageId: "k1"` in a thread of its own, then
2. call `message/send` on any agent card with `taskId` set to another agent's thread and `messageId: "k1"`,

and get that thread's history back without ever becoming a participant. `tasks/get` on the same thread was
correctly refused.

## Change

When the key matches an earlier envelope and the new request names a thread, the bus now runs the same
participant check before returning the earlier envelope. A sender that may not post there gets the usual
`Forbidden("not a participant of this thread")`. A real retry from a participant (or an agent that joined
through the first send) is unaffected: the first send already made it a participant.

The check sits inside the idempotency branch rather than moving the thread lookup above it, so the main send
path and the hunks of open pull requests around it are untouched.

## Trade-offs and assumptions

- The check is duplicated (four lines) instead of shared with the main path. Sharing it would mean moving the
  thread lookup, which open PRs edit right next to.
- A participant that reuses a key in another thread it belongs to still gets the earlier envelope back, as
  before. That is the existing idempotency contract; only the access rule is new.
- The observer (`sender=None`) path is unchanged: the observer may read every thread anyway.

## Not done

- The A2A bridge still answers "unknown task" for `tasks/get` but "not a participant" for `message/send` on a
  thread the caller can't see; both already reveal that the thread exists.
- No migration: nothing stored changes.
