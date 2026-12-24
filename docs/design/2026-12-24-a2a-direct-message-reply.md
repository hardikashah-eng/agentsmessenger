# A2A proxy: post a peer's direct Message reply instead of failing the thread

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`A2AProxy.handle` (the non-streaming outbound path) sends `message/send` (`SendMessage` on 1.0 peers) and
then reads `task["status"]["state"]` to decide whether to poll. The A2A protocol lets a peer answer
`message/send` with either a Task or a Message; a direct Message is the usual reply for a simple,
stateless answer that needs no task. (This reading of the spec is from memory, not re-checked here.)

`A2AClient.send` unwraps the result with `kind_value` and drops the kind, so the proxy gets the Message
dict, finds no `status`, raises `KeyError('status')`, and the broad `except` posts
`A2A proxy error: 'status'` and sets the thread to `failed`. The remote agent answered, but the
answer is lost and the requester sees a failure. Both protocol versions are affected.

## Change

- Right after `send`, if the reply has no `status` and has a `parts` list (the shape of a Message),
  `handle` calls a new `_post_message` and returns: the Message's text parts become the result text,
  its data parts the payload, tagged `_a2a: {a2a_message_id, a2a_state: "completed"}`, and the thread
  is set to `done`. Nothing is polled, since a Message has no task to poll.
- Anything else goes through the task path unchanged; a reply with neither `status` nor `parts`
  still fails as before.

## Alternatives considered

- Return the kind from `A2AClient.send`. Cleaner typing, but it changes a public client method's return
  shape for every caller and touches lines that open A2A PRs also edit.
- Teach `task_outcome` to read Messages. The crash happens before `task_outcome` (in the polling loop's
  condition), so the loop would still need a guard.

## Trade-offs and assumptions

- A direct Message is treated as final and successful (`completed`). A peer that returns a Message to
  say "I failed" will show up as a result whose text says so, not as a failed thread.
- File parts in the Message are dropped, as `task_outcome` already drops them for tasks.
- Detection is by shape (no `status`, has `parts`), so it works for 0.3 (`kind: "message"`) and for 1.0
  (`{"message": {...}}` unwrapped by `kind_value`) without new protocol branches.
- The streaming path (`_handle_stream`) is untouched.

## Tests

`tests/test_a2a_proxy_direct_message.py`: a 0.3 and a 1.0 peer answering with a Message (fail on main
with the proxy error), and a Task reply that still goes through the task path.
