# A sign-off request is retired when a newer result supersedes it

Status: proposed (draft PR) · Date: 2026-12-22 · Area: owner sign-off (`signoff.py`)

## Problem

When a reviewer agent approves a result on a task that needs the owner's sign-off, the task waits in
`verifying` with `verification.signoff.state == "waiting"` for that result (`signoff.result_seq`).

The worker can still post a newer result while the owner hasn't decided. `maybe_verify` starts a new
review of it, but nothing touched the old request, so it stayed `"waiting"`:

- If the new reviewer rejected the newer result, the work went back to the worker and the thread was
  `working`, yet `require_signoff(thread, False)` (and `null`) still refused with `signoff_waiting`
  ("It's already waiting for your sign-off"). There was nothing to sign off and no way to clear it
  short of approving a later result.
- If the owner had switched sign-off off meanwhile and the reviewer approved, the thread closed with a
  request still marked `"waiting"`.
- If the owner gave a verdict during the newer review (an override), the old request was marked
  `"signed"` / `"sent_back"` even though the verdict was about the newer result.

## Change

- `SignoffMixin.signoff_waiting(t)` says whether the request is **live**: state `waiting`, thread in
  `verifying`, review `pending` with the owner as verifier, and `signoff.result_seq` equal to the result
  now under review. `require_signoff` refuses only while it is live.
- `signoff_gate` handles a `waiting` request first, for every verdict: the owner's verdict on a live
  request marks it `signed` / `sent_back` as before; any other verdict (an agent's verdict on the newer
  result, or the owner's override during that newer review) marks it `superseded`, with
  `superseded_by` set to the result the verdict is about. An approval that still needs sign-off then
  opens a fresh request for the newer result.

Only `signoff.py` changes; the router is untouched.

## Trade-offs and assumptions

- Retiring happens at the next verdict, not the moment the newer result arrives (that would need a hook
  in `router.maybe_verify`). Between the two, the record still says `waiting`, but `signoff_waiting`
  treats it as not live, so nothing is blocked and the home page (which already checks the verifier)
  doesn't show it as waiting on the owner.
- `superseded` is a new value of `signoff.state`; clients that only look for `waiting`, `signed` and
  `sent_back` see it as "not waiting", which is correct.
- The reviewer that approved the superseded result gets no reputation change for it: the owner never
  judged that result.

## Tests

`tests/test_signoff_superseded.py` (bus level, no HTTP): a newer result unblocks switching sign-off
off; a rejected newer result leaves the request `superseded`; an approved newer result either closes
(sign-off off) or asks again for the newer result; a live request still blocks and is signed by the
owner; an owner override during the newer review doesn't sign the old result.
