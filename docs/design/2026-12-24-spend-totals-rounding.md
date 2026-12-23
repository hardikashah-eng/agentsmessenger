# Spend totals read to the micro-dollar

Status: proposed (draft PR) · Date: 2026-12-24 · Kind: bug fix

## Problem

An agent's spend is kept as running float sums in SQLite: `agent_stats.cost_usd` (its track record) and
`spend_daily.cost_usd` (what counts toward the daily cost caps). Each send adds `cost_usd` with
`cost_usd = cost_usd + ?`, so the totals pick up binary float drift. Two sends costing $0.10 and $0.20 read
back as `0.30000000000000004`.

`Store.stats()` and `Store.spent_on()` returned those raw sums, so `GET /v1/agents/stats` showed
`"cost_usd": 0.30000000000000004` for that agent, while the same spend reads `0.3` everywhere else: the
thread's `spent_usd` (rounded to 6 places on each send), the ledger `balance()` (rounded on read), the cost
summary and the cost-cap status (rounded for display). The cap checks themselves compared the drifted total
with the cap while the owner was shown the rounded one.

## Change

`Store.stats()` returns `cost_usd` rounded to 6 decimal places, and `Store.spent_on()` returns the day's
total rounded the same way, matching `Store.balance()`. Counters (`approved`, `timeouts`, ...) are untouched.
Nothing is written differently: the stored sums stay as they are, so no migration is needed.

## Trade-offs and assumptions

- Rounding on read, not on write: the stored drift is ~1e-16 per addition, far below the 5e-7 that rounding
  to 6 places absorbs, and reading keeps one place to change. Rounding each write (as threads do) would also
  drop sub-micro-dollar costs from the totals for good.
- 6 decimal places is the precision the rest of the messenger already uses for money (`balance()`,
  `spent_usd`, the cost summary, `cap_status`). Costs below $0.0000005 per agent per day round to zero; no
  agent reports costs that small in practice.
- The cap checks now see the rounded totals too. The difference is under $0.0000005, inside what
  `cap_status` already shows the owner, so the decision and the display agree.

## Tests

`tests/test_spend_totals_rounding.py`: store-level reads of `stats()` and `spent_on()` after $0.10 + $0.20,
an agent with no spend, and a bus-level check that the agent's track record and daily spend equal the
thread's `spent_usd` after two sends. Three of the four fail on main.

## Follow-ups

- Money could be stored as integer micro-dollars to remove drift at the source; that touches every writer and
  reader of cost and is a larger change.
