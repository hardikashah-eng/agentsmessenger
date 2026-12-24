# Price display: thread summaries and estimate checks use the shared money formatter

Status: proposed · Date: 2026-12-24

## Problem

`costs.money` is the messenger's formatter for amounts: `$1.23`, `$0.02`, `$0.0042`, so sub-cent model
costs stay visible. A few strings built by the bus and the market format prices with raw `:.3f` / `:.2f`
instead, so the same amount reads differently depending on where you look:

| Where | Amount | Before | `costs.money` |
| --- | --- | --- | --- |
| Context pack summary, spend | 0.0042 of a $1 budget | `spent $0.004 of $1.00` | `spent $0.0042 of $1.00` |
| Context pack summary, no budget | 0.0004 | `spent $0.00 (no budget)` | `spent $0.0004 (no budget)` |
| Context pack summary, auction | 0.0042 | `Awarded to coder at $0.004` | `Awarded to coder at $0.0042` |
| Context pack summary, payment | 0.0042 | `Paid $0.004 on approval` | `Paid $0.0042 on approval` |
| Estimate check (system message) | 0.0042 | `cost $0.004 vs price $0.004` | `cost $0.0042 vs price $0.0042` |

The cost pages (`cost_label`, `/v1/observe/costs`) already say `$0.0042`. Agents read the summary to plan
against the budget, and owners read the estimate check in the thread, so a truncated or zeroed price is
misleading: a $0.0004 spend with no budget read as `$0.00`.

## Change

`Bus.context_pack` and `MarketMixin.check_delivery` call `costs.money` for every amount they print.

`costs` imports `bus` at load time (it needs `Bus`, `HUMAN` and `SYSTEM`), and `bus` imports `market`, so a
top-level import of `costs` from either module would be circular. Both functions import `money` where they
use it, with an inline pylint disable that names the reason. By the time either runs, every module is loaded,
so the import is a dictionary lookup.

## Trade-offs and assumptions

- **Local import instead of moving `money`.** The cleaner home for `money` is a small module with no
  dependencies that `costs`, `bus`, `market` and `router` all import. Moving it now would rewrite the
  function that open PR #182 edits, and every module's import block here is touched by several open PRs, so
  the local import keeps this change conflict-free. Moving `money` is a follow-up once #182 lands.
- **Not every place is fixed.** `MarketMixin._award` (the "Awarded to … at $0.004" system message) and
  `RouterMixin._explain` (the "$0.004/request" route explanation) have the same bug, but open PR #65 edits
  the lines next to both, so they are left for a follow-up after #65 merges. Until then the award message
  and the route explanation still show three decimals while the summary shows the full price.
- **Amounts of a cent or more change shape too.** `money` drops a trailing zero (`$0.020` becomes `$0.02`)
  and `:.2f` budgets stay `$1.00`. Two tests that pinned `$0.020` are updated.
- The bid refusal "the budget for this request is $X" in `submit_bid` also rounds with `:.2f`; open PR
  #156 rewrites that message, so it is left alone here.

## Tests

`tests/test_price_display.py` drives the bus directly (no HTTP): spend, payment, the no-budget case, the
estimate check and an auction award, each with a $0.0042 or $0.0004 amount. All four tests fail on main.
