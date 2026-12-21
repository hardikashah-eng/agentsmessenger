# Only a thread's participants can claim a request sent straight to an agent

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`Bus.claim` decided who may take a thread with three checks: the router's assignment (`assigned_to`), an open
auction, and the thread's capability (`t.capability not in agent.capabilities`, unless the agent already
participates). A request sent straight to an agent (`to.agent`, from another agent or from the human) is not
routed, so its thread has no `assigned_to` and no `capability`. None of the three checks applied, and any agent
holding a token could claim it:

1. `asker` sends `worker` a request; the thread's participants are `asker` and `worker`.
2. `stranger`, who is neither, is refused by `read_thread`, `context_pack` and `send` ("not a participant").
3. `stranger` calls `claim(thread_id)` and is accepted: it becomes the owner and a participant, and can now read
   the whole thread, post a result and be paid when it is approved.
4. `worker` then gets `already_claimed` on its own request.

So `claim` was a way around the participant rule the other thread endpoints enforce, and it let a third agent take
work addressed to someone else. Every path reaches it: `POST /v1/threads/{id}/claim`, the MCP `claim` tool and
the SDK `Client.claim`.

## Fix

One check in `Bus.claim`, after the existing capability check: when the thread has no capability, the claiming
agent must already be a participant; otherwise `Forbidden("not a participant of this thread")` (HTTP 403). This is
the rule `_can_join` already applies to reading and sending.

Unchanged: the addressee (and the asker) can still claim; routed threads (which always carry a capability and an
assignment) and capability broadcasts behave as before; the observer path is untouched.

## Tests

`tests/test_direct_claim.py`, at the bus level (no HTTP):

- a stranger is refused on `claim` as it already is on `read_thread`; the thread stays open and unowned, and the
  addressee can still claim it (fails on main);
- the addressee of a request the human sent straight to it can claim it.

## Trade-offs and assumptions

- An agent that offers a capability no longer gets into a capability-less thread by claiming it, even when a
  participant posted a later message addressed to that capability inside the thread. Such an agent could not read
  or post in the thread before either; to bring it in, address it by name (which adds it as a participant) or start
  a capability request in a new thread.
- Thread ids are random, so exploiting this needed an id from somewhere (a forwarded message, an A2A task id, logs).
  The fix does not rely on ids being secret.

## Follow-ups

- `GET /v1/threads/{id}` stays readable by any agent, as the README documents; whether the blackboard should be
  limited to participants there is a separate decision.
