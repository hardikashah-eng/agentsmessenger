# Refused sends don't use up an agent's per-minute quota

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

`Guards.check_send` ran the per-agent rate check (`max_messages_per_agent_per_minute`, 60 by default)
before it checked the thread, and the rate check recorded the send as it passed. So every send the bus
went on to refuse still counted:

- a closed, paused or full thread, or one waiting on a human (`check_send` itself);
- a thread over its budget, or a sender over a hard cost cap (`check_spend`, which runs after it).

An agent retrying against a paused thread (a common pattern: back off a little and try again) used up
its whole minute of quota there, and was then answered `429 rate_limited` on every other thread too,
including ones where it had real work to deliver. The refusal it should have seen (`thread_paused`) turned
into a messenger-wide lock-out for up to a minute.

## Fix

Split checking from counting.

- `Guards._check_rate` only checks: it drops timestamps older than a minute and refuses with
  `rate_limited` when the sender is at the limit. It no longer appends.
- New `Guards.record_send(sender_id)` appends the timestamp.
- `Bus.send` calls `record_send` right after `store.append`, so only stored envelopes count.

`Bus.send` runs under the store's lock (`_serialized`), so the check and the later record can't be
interleaved by another send from the same agent; the limit is still exact.

## What stays the same

- An accepted send counts once, exactly as before; the 61st accepted send within a minute is refused.
- Order of refusals is unchanged: a paused agent is answered `agent_paused` first, then an agent over
  its quota is answered `rate_limited` before any thread or cost refusal.
- Human observer sends were never rate-limited and still aren't. Idempotent replays return the stored
  envelope before any check and still don't count.

## Trade-offs

- The recorded timestamp is taken after the envelope is stored rather than at check time. The gap is the
  time to plan a route and append one row, so the window slides by milliseconds at most.
- A send refused for being over the quota still isn't counted (as before), so a tight retry loop is
  answered cheaply but isn't punished further. Refused sends are now free against the quota; the other
  guards (pause, loop detection, budgets, caps) are what stop a misbehaving agent there.
- If a later step raises after the envelope is stored, the send still counts, because it was stored.

## Tests

`tests/test_rate_quota.py`, at the bus level:

- refused sends on a paused thread leave the quota intact (fails on main: `rate_limited` on the next thread);
- sends refused by a hard cost cap leave the quota intact (fails on main);
- accepted sends are still limited, and `rate_limited` still comes before `thread_paused`.
