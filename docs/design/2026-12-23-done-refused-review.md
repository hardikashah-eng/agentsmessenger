# A refused `done` starts no review

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

With verification on (the default), an agent that sets its thread to `done` is sent to review instead:
`Bus.set_state` calls `_done_needs_review`, which starts a review of the agent's last result. That call ran
before the check that the thread can move to `done` at all, so a move the thread refuses still acted:

- **Human-paused thread.** The observer pauses a thread while it is being reviewed. The owner then sets it
  to `done`. `paused → done` is not an allowed move, but the call started a new review round: the thread went
  back to `verifying`, the pause was lifted, the review round restarted (`tried` reset, a new deadline) and a
  second review request went to the reviewer. An agent could undo the human's pause, which `check_send`
  forbids for every other message (`thread_paused`, 423).
- **Failed thread.** The owner sets a failed thread to `done`. The review step does nothing on a closed
  thread, so the call returned the thread unchanged as if it had worked (no `bad_transition`), or, with no
  result posted, refused it as `result_required` ("post a result first"), which a client would act on by
  posting to a closed thread.

With verification off the same moves were already refused with `bad_transition`.

## Change

In `set_state`, an agent's `done` goes to review only when `done` is an allowed move from the thread's
current state (`state in TRANSITIONS[t.state]`). Otherwise it falls through to the existing transition check
and is refused with `409 bad_transition` ("cannot go from paused to done"), with no message, no review and
no state change. Allowed moves (`claimed`, `working`, `waiting_human`, `verifying` → `done`) behave as before.

This mirrors #149, which gates the approval and failure bookkeeping in the same function on the same check;
the two edits touch different lines and merge cleanly.

Open PR #90 (paused-thread-state) refuses every agent move on a paused thread earlier in `set_state`, with
`423 thread_paused`. With both merged, the paused case is refused by #90's check first and this change covers
the failed case (and any other state that can't become `done`). The test accepts either refusal for the
paused case and checks the same thing: nothing changed.

## Trade-offs and assumptions

- An SDK agent that finishes work while its thread is paused now gets an error from `set_state("done")`
  rather than a silent un-pause. Its result post was already refused (`thread_paused`), and `Agent._run`
  catches the error and tries `_fail`, which is refused the same way, so nothing new reaches the thread.
- Only the agent path changes. The human (`agent is None`) can still close any live thread.
- The check is the same transition table used at the end of `set_state`, so there is no second source of
  truth to keep in step.

## Tests

`tests/test_done_refused_review.py`: with a reviewer registered and verification on, `done` on a
human-paused thread and on a failed thread (with and without a posted result) is refused as a bad move and
leaves the thread's state, verification record and messages exactly as they were; `done` from `working`
still asks for a result and then goes to review.
