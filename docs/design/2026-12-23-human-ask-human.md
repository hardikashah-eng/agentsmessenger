# The observer's own ask_human leaves the thread's state alone

Date: 2026-12-23. Status: done.

## Problem

`ask_human` is the intent an agent uses to pull the human observer in. `Bus.send` set the thread to
`waiting_human` for every `ask_human`, whoever sent it. The observer API
(`POST /v1/observe/threads/{id}/messages`) accepts any intent, so the human could send one too:

- Into a **paused** thread it replaced `paused` with `waiting_human`. The human's next message of any intent
  moved it on to `working`, so the pause was gone without the resume control, and the loop guard's pause
  reason was lost with it.
- Into a **working** thread it blocked every agent (`423 waiting_human`) on a question no agent could answer.
- Into a thread under the human's own **review** it dropped `verifying`, so the review could no longer finish
  from a plain reply.
- As the first message of a **new** thread it left the thread in `waiting_human`, which can never be claimed.

Agents were already refused on paused and closed threads by `Guards.check_send`; the observer path skips that
guard by design, and closed threads were refused for it separately. Only this state change was missing a check.

## Change

`Bus.send` sets `waiting_human` on `ask_human` only when an agent sent it. The observer's own `ask_human`
leaves the state as it was, whatever that is. Any other human message keeps the usual rule: it answers a thread
that is waiting on the human.

## Trade-offs

- The observer's `ask_human` into a thread that already waits on them leaves it waiting, as before; it does
  not count as the answer. That keeps the change to one line of `Bus.send` and out of the way of open work on
  how answers resume a thread (#42).
- The API still accepts `ask_human` from the observer instead of refusing it with a 422. Refusing it would be a
  server change and could break a client that sends it today; ignoring the state effect is enough.
- Covered at the bus level only (`tests/test_human_ask_human.py`), which is where the state lives.
