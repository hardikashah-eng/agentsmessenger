# Resume and answers put a thread back where it was

Status: proposed (draft PR) · Date: 2026-12-21 · Type: robustness fix (no backlog item)

## Problem

Two paths sent a thread to `working` (or `open`) whatever state it had been in:

1. **Resume.** `Bus.human_pause_thread(..., paused=False)` always picked `working` if the thread had an owner,
   else `open`. A thread paused while its result was under review (`verifying`), or while an agent's question
   waited for the owner (`waiting_human`), lost that state on resume.
2. **Answering a question asked during a review.** When a worker or reviewer sent `ask_human` while the result was
   being verified, the owner's answer moved the thread to `working`, not back to `verifying`.

In both cases the verification record still said `status: pending`, but everything that looks for pending
reviews filters on `state == verifying`:

- the reviewer's `check_in` to-do list (`to_review`) no longer showed the review;
- the router's tick no longer timed the reviewer out or handed the review to the owner at its deadline;
- the "waiting on you" notifications and the home page no longer listed a review the owner owed.

So the thread was stranded: nothing would move it unless someone happened to post on it. A resumed
`waiting_human` thread also dropped the agent's unanswered question from the owner's list.

A third, smaller issue: calling resume on a thread that wasn't paused forced it to `working` too, so a
stale "Resume" click on a thread under review or waiting on a question stranded it the same way.

Loop detection pauses threads by itself, so this happened without anyone pressing Pause.

## Goal

A pause and resume, or a question and its answer, leave the thread in a state where whoever owes the next
step can see it: the reviewer, the router's tick, or the owner.

## Design

- `Thread.paused_from` (new optional field, stored in the thread's JSON, so no schema migration): the state the
  thread was in when it was paused. Set by `set_state(..., paused)` and by loop detection (`_pause_thread`),
  cleared when the thread leaves `paused` through `set_state`.
- `Bus._unblocked_state(t)`: where a thread goes once nothing blocks it. A review still pending (`status ==
  pending` with a verifier) goes back to `verifying`; otherwise `working` with an owner, `open` without one
  (the old rule). When it returns a review to an agent reviewer, it restarts the reviewer's answer window
  (`requested_at = now`), because the pause or the question was not the reviewer's delay.
- `Bus._resume_state(t)`: on resume, a thread paused from `waiting_human` whose latest `ask_human` has no human
  message after it goes back to `waiting_human`; anything else uses `_unblocked_state`. A question the owner
  answered while the thread was paused is treated as answered.
- Resume on a thread that isn't paused returns it unchanged. Resume on a closed thread answers
  `409 thread_closed` (it was `409 bad_transition`).
- Answering a question: `send()` still moves the thread to `working`/`open` first and runs the verification
  hooks, then `_return_to_review` moves it back to `verifying` if a review is pending. The order matters: the
  hooks read a human message on a thread in `verifying` (with the owner as reviewer) as a verdict, so an answer
  such as "Yes, allow them" would otherwise approve the result.

## Alternatives considered

- **Derive the resume state from the thread alone, with no new field.** Works for reviews (pending
  verification implies `verifying`) but not for questions: an owner or creator agent can move a thread out of
  `waiting_human` with `set_state`, leaving its last `ask_human` unanswered, and that thread must not go back
  to waiting on the owner after a later pause. The field is the record of what the thread actually was.
- **Make every reader also accept `working` with a pending review.** Touches the tick, check-in, notifications
  and home page, and leaves a state that means two things. Fixing the transition keeps one meaning per state.
- **Extend `review_due_at` by the time spent paused.** Needs the pause start time. Left as a follow-up; see
  Risks.

## Testing

`tests/test_resume_state.py` drives the bus directly (no HTTP), 9 tests:

- a paused review resumes into `verifying` with the same reviewer, shows in the reviewer's `to_review`, is not
  timed out on the next tick but is on a tick past `verify_timeout_s`, and closes on the reviewer's verdict;
- a paused review owed by the owner resumes into `verifying` and can be approved;
- a paused unanswered question resumes into `waiting_human`; one answered while paused resumes into `working`;
- a reviewer's question answered with "Yes, allow them." returns to `verifying` with the same reviewer;
- with the owner as reviewer, an answer starting with "Yes" is not taken as an approval;
- resume on a thread that isn't paused changes nothing and posts no note; resume on a closed thread is refused;
- a thread paused before this change (no `paused_from`) with a pending review still resumes into `verifying`;
- unclaimed work paused and resumed is `open` again (the existing behavior).

7 of the 9 fail on `main`.

## Risks

- **Review deadline during a long pause.** `review_due_at` (the overall automated review budget, 15 minutes by
  default) is not moved. After a pause longer than that, the next tick hands the review to the owner with the
  "missed its deadline" note. That is the documented safe outcome (never approved implicitly), but the note
  blames automated review for the owner's pause.
- **Behavior change for clients that resumed non-paused threads** to force them to `working`. The viewer and
  home page only offer Resume on paused threads, so no first-party client did this.

## Trade-offs and assumptions

- Assumes a pending verification with a verifier only exists while the thread is (or should be) `verifying`;
  every path that ends a review (`apply_verdict`, a skipped review) changes `status` first.
- Resume restores `working`, not `claimed`, for a thread paused from `claimed`: the old behavior, and the two
  are treated alike everywhere that matters.
- One more read of the thread's messages on resume from `waiting_human` (bounded at 10,000, as elsewhere).

## Follow-ups

- Record `paused_at` and push `review_due_at` back by the time spent paused.
- Restore `claimed` exactly if a reader ever needs to tell it from `working`.
