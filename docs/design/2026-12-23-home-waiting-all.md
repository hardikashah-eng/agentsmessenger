# Home page: list everything waiting on the owner

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

`Home.summary()` built "Waiting on you" from `store.list_threads(200)`: the 200 threads changed most recently.
A question from an agent (`waiting_human`) or a result only the owner checks (`verifying` with the human as
verifier, which includes owner sign-off) drops off the list as soon as 200 other threads change after it.

Nothing else moves such a thread forward: the agent waits for an answer, the result waits for an approval.
Meanwhile the notifier reads waiting threads by state (`threads_in_states(["waiting_human", "verifying"])`),
so it can tell the owner about an item, link to the home page, and the page doesn't show it. The waiting count
in the tab title and on the app icon undercounts the same way.

200 is easy to pass: one owner with a few agents on recurring schedules opens dozens of threads a day.

## Change

- `store.threads_in_states_newest_first(states)`: every thread in the given states, most recently changed
  first, with no cap.
- `home.waits_on_you(t)`: the one rule for "waits on the owner" (a question, or a result whose verifier is the
  human or nobody), used by the summary loop.
- `Home.summary()` keeps reading the 200 newest threads for "In progress" and "Done", then adds every older
  thread that `waits_on_you`. Anything outside the newest 200 changed before all of them, so appending keeps
  the list newest first. A thread is never listed twice.

## Trade-offs and assumptions

- The waiting list has no cap. It is the list the owner has to act on, and it is bounded by what agents are
  blocked on; a very long list is itself the signal. Each row reads the thread's last question or result, so a
  huge backlog makes the page slower; a cap with a "+N more" line is a follow-up if that shows up.
- Older threads reviewed by an agent are not added: they are in progress, not waiting on the owner, and "In
  progress" stays the 30 most recent from the newest 200 as before.
- A new store method instead of changing `threads_in_states`, which an open PR (#55) already changes, so the
  two don't conflict and the home page doesn't depend on that method's default limit.

## Tests

`tests/test_home_waiting.py` (bus level): an old question, an old result for the owner to check, newest-first
order without duplicates, and an agent-reviewed thread kept out. All three fail on main.
