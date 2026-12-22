# State-change reasons: clip them so a long one can't break a change halfway

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

`POST /v1/threads/{id}/state` (and the MCP `set_state` tool, and `Bus.set_state` itself) take a free-text
`reason` with no length limit. The bus quotes it in system messages, whose `text` may be at most 20,000
characters (`EnvelopeIn.text`). A reason of about 19,970 characters or more made that message fail
validation, and the failure happened after the thread had already been saved:

- **A worker fails with a long reason.** `set_state(failed)` records the failure, `reroute` saves the thread
  as open and assigned to the next agent, then builds "Router: A failed: <reason>. Reassigned to B." That
  message raises, so `_send_work` never runs. B is assigned work it never received. After the claim timeout
  the router marks B as having not picked it up (a timeout and a failure against B's record) and moves on.
  The caller gets a 500.
- **Any other state change** (working, done, failed with nobody left, an observer pause) is saved, then the
  "set state to ..." event fails to store: the thread's history loses the change and the caller gets a 500.
- The reason is also kept as `routing.last_reason` and copied into the next agent's handoff packet
  (`from.reason`), which the packet's trimming never shortens.

Reproduced on main: a 19,990-character reason left the thread open, assigned to writer-b, with no work
copy for writer-b and no "rerouted" event.

## Change

`Bus.set_state` clips `reason` to 500 characters (499 plus "…") before anything else, with a module-level
`clip_reason()` in `bus.py`. Every caller goes through it: HTTP, MCP, the SDK and A2A, and the observer's
pause (`human_pause_thread`). Short reasons are unchanged.

500 characters is a short note: the SDK already sends at most 200 for a failure, a hand-off's reason is
clipped to 160, and packet text gists to 600. It keeps every system message that quotes a reason far
below 20,000 and keeps the handoff packet's `from.reason` small.

## Alternatives

- **Refuse long reasons at the API (422).** Clearer to the caller, but an agent that puts a stack trace in
  its failure reason would then fail to mark the work failed at all, which is worse than a clipped note. It
  also misses non-HTTP callers. Not done; could be added later on top of the clip.
- **Make `set_state` all-or-nothing** (validate every system message before saving). The right long-term
  shape, but a larger change across `set_state`, `reroute` and `_escalate`, all touched by open PRs.

## Trade-offs

- Agents lose the tail of a reason over 500 characters. The full text was never shown anywhere useful; the
  agent's own messages in the thread can carry details.
- Existing threads that already hold a long `last_reason` keep it.

## Tests

`tests/test_state_reason_limit.py` (bus level): the next agent gets its work copy after a long-reason failure;
failure with nobody left, other state changes and an observer pause still record their event; short reasons
are kept as written. All four fail on main.
