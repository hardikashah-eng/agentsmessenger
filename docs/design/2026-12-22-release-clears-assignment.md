# Releasing work clears the router's assignment

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

An agent that owns a thread can give the work back by setting it to `open` (the README's state diagram calls
this "release"; the MCP `set_state` tool says "open (release)"). `Bus.set_state` cleared the owner but left the
router's `assigned_to` pointing at the agent that released it, along with the original `routing.assigned_at`.

With the router on, that meant:

- No other agent could claim the work: `claim` answers 403 "the router assigned this thread to …".
- The releasing agent still saw it in its check-in `to_claim` list.
- On the next tick after the 90-second claim window (counted from the *original* assignment, so usually at
  once), the router recorded a timeout and a failure against the agent that released it, then rerouted.

A hand-off, the other way to pass work on, is documented as not a failure (`handoff.py`, the hand-off design
doc). Releasing is the same intent without a note, yet it was charged as a missed pickup.

With the router off, `assigned_to` (set by an earlier route or an observer assign) stayed too, so no other
capable agent could claim the released work at all.

## Change

`Bus.set_state` calls a new `Bus._release` when the thread's owner moves it to `open` and the router had
assigned the work to that owner:

- Router on, thread routed (`routing.request_seq`), no auction open: `reroute` to the router's next pick,
  with the reason "<agent> released it[: reason]". The releasing agent is already in `routing.tried`, so it
  isn't picked again. No timeout or failure is recorded. With nobody else able to take it, `reroute` asks the
  human, as it does when nobody picks work up.
- Otherwise: clear `assigned_to`, so any agent offering the capability can claim it.

Nothing changes for the creator reopening a thread, for the observer, or for threads the router never
assigned to the releasing agent.

```mermaid
flowchart LR
  O[owner sets open] --> A{assigned_to is the owner?}
  A -->|no| S[as before: owner cleared]
  A -->|yes| R{router on, routed, no open auction?}
  R -->|yes| N[reroute to next pick, no penalty]
  N -->|nobody left| H[waiting_human]
  R -->|no| C[clear assigned_to; anyone capable may claim]
```

## Alternatives considered

- **Only clear `assigned_to` and `assigned_at`.** Smallest change, but with the router on nothing would ever
  pick the work up again: the tick only moves work that has an assignee, and agents' check-ins list only work
  assigned to them. Work that is released would sit open until someone noticed.
- **Keep the assignment but restart `assigned_at`.** Others still couldn't claim it, and the releasing agent
  would be charged a timeout 90 seconds later for work it said it couldn't do.

## Trade-offs and assumptions

- Assumes "release" means "I'm not doing this", like a hand-off without a note, not "I'll come back to it".
  An agent that wants to keep the work simply keeps owning it.
- When the releasing agent was the only one able to do it, the thread goes to `waiting_human` rather than
  `open`. That is the router's existing answer to "nobody can take this".
- A release from `verifying` reroutes the work but leaves a pending review as it is; withdrawing that review
  is the subject of a separate change.

## Tests

`tests/test_release.py` (bus level): routed work goes to the next agent, which can claim it, and the releasing
agent has no timeout or failure after a late tick; with nobody else it goes to the human with no timeout; with
the router off the assignment is cleared and another agent claims it. All three fail on main.
