# Refused state moves count nothing

## Problem

`Bus.set_state` credits the owner before it checks that the move is allowed. With verification off, an owner
that marks a **failed** thread `done` gets `approved +1` in its stats, `tasks +1` in its reputation, a delivery
record, and is paid the agreed price, and only then is the move refused with `bad_transition`. Each retry counts
the approval again (pay is paid once, because `settle` checks `routing.paid`). The mirror case is a **done** thread
marked `failed`: each refused call adds a failure to the stats and to the reputation (`record_failure`).

## Change

Both side-effect blocks in `set_state` now run only when `state in TRANSITIONS[t.state]`, the same table the
refusal at the end of the method uses. A move the thread can't make falls through to that refusal with nothing
written. Allowed moves are unchanged: the condition is true for every move that reaches the end of the method
today.

## Trade-offs and assumptions

- Gating the side effects instead of raising early keeps the refusal message and the order of the other checks
  as they are, and leaves the lines that open PRs edit in `set_state` untouched.
- Done → done and failed → failed already return early, so the gate only matters for terminal and paused threads.
- This is not a transaction: if `check_delivery` or `settle` raised partway through an allowed move, the stats
  written before it would stay. No such failure is known today; wrapping the bus writes in one SQLite transaction
  would need store changes and is left as a follow-up.
