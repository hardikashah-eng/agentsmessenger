# Router tick: one failing thread no longer stops the others, or the schedules

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

The server's ticker runs, every two seconds:

```python
try:
    bus.tick()
    app.state.scheduler.safe_tick()
except Exception:
    log.exception("router tick failed")
```

`bus.tick()` walks every open or verifying thread in one loop (after closing auctions whose window ended,
in another loop). Nothing inside either loop catches errors. So if the step for one thread raises — a
locked or full database part-way through a reroute, a stored row the code can't read, a bug in one branch —
then on that tick:

- every thread after it is skipped: stalled work isn't reassigned, silent reviewers aren't replaced, and
  auctions that should close stay open;
- `scheduler.safe_tick()` never runs, because it sits in the same `try` after `bus.tick()`.

The failing thread is left as it was, so it fails again on the next tick, and the next. One stuck thread
stops every schedule and every other reroute until someone fixes the data or restarts with a fix.

#94 ("schedule tick isolation") isolates schedules from each other inside `Scheduler.tick()`; it doesn't
touch the router's loop or the server's ticker, so it doesn't cover this.

## Fix

- `RouterMixin.tick()` runs each thread's step through `_tick_step()`, which logs the error with the thread
  id and returns `False`. The per-thread body moved, unchanged, into `_tick_thread()`; its `continue`
  became `return`. A failing thread is not in the returned list.
- `MarketMixin.tick_market()` closes each due auction through the same `_tick_step()`.
- New `RouterMixin.safe_tick()`: `tick()` that logs instead of raising (for failures outside any one thread,
  such as the query that lists threads).
- The server's ticker calls `bus.safe_tick()` instead of `bus.tick()`, so `scheduler.safe_tick()` always
  gets its turn. That is a one-line change, chosen so it doesn't touch the lines that #27 and #37 add to the
  same loop.

## Trade-offs and assumptions

- **Skip and retry, not quarantine.** A thread that keeps failing is retried, and logged, on every tick
  (every 2 s by default). Pausing it after N failures would quiet the log but needs new state and a way to
  surface it to the owner; left as a follow-up.
- **No rollback.** A step that fails halfway keeps whatever it already saved (for example the timeout
  counted against the agent before the reroute raised), and may count it again on the next try. That was
  already true before; isolating the thread doesn't make it worse, and the store has no transactions to
  undo it.
- The server's `except` around the scheduler stays, with its old message; it now only guards the scheduler,
  which already logs its own errors.
- `bus.tick()` itself still raises for errors outside a thread's step, so callers and tests that want to see
  them still can.

## Tests

`tests/test_tick_isolation.py` (all three fail on `main`), bus-level with no HTTP: a reroute that raises
for one thread still reroutes the other; an auction that fails to close still lets the other close; and
`bus.safe_tick()` logs a store failure instead of raising.
