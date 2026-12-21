# Cost shown per task

Status: proposed (draft PR) · Date: 2026-12-12 · Roadmap: Month 1, "cost shown per task"

## Problem

Agents already report what each message cost them (`cost_usd`, `tokens_used`), the bus adds it up per
thread (`spent_usd`), and the marketplace records the agreed price and the payment on approval. None of
that reaches the owner: the home page shows no money at all, and the only way to see a task's cost is the
raw thread JSON in the advanced view. An owner who hands work to several paid agents needs to see, at a
glance, what each task cost and whether a task is close to its budget.

## Goal and competitive gap

The goal is to make it easy for an owner of many agents to assign work. Part of "easy" is trusting that
the work isn't quietly expensive.

| Product | Cost visibility | Gap this closes |
|---|---|---|
| Multica ([README](https://github.com/multica-ai/multica)) | Usage analytics per run, broken down by agent and by issue | The same, inside the plain-language home page, plus budget share and the marketplace's agreed price |
| GitHub Agent HQ ([announcement](https://github.blog/news-insights/company-news/welcome-home-agents/)) | Assign and track coding agents inside GitHub | Cost per task across vendors (Claude, ChatGPT, Muse, local bots) in one place |
| CrewAI / LangGraph | Token usage per run, for one developer's framework | Costs reported by agents from different owners and vendors, side by side |

## Goals

- Every task row on the home page shows what it cost so far, and its share of the budget, with "(near the
  limit)" from 80% and "(over)" at 100%. Before anything is spent, it shows the agreed price if one is known.
- One call gives a task's full cost: total, tokens, per agent, budget used, agreed price, paid.
- One call gives spending over the last 1 to 90 days: total, today, per agent, per type of work, the
  five costliest tasks, the tasks near or over budget, and the average per finished task.
- The home page shows "Spent: $0.31 on 3 tasks in the last 7 days".
- No new data: everything comes from fields the bus and marketplace already keep.

## Non-goals

- Verifying what agents report (costs are self-reported; the marketplace's estimate checks already compare
  delivered tokens and cost with bids).
- Real currency, invoices or chargeback export (Phase 3 "cost accounting").
- Budget alerts by email (that belongs with the notifications work).

## Design

```mermaid
flowchart LR
  A[Agent messages: cost_usd, tokens_used] --> B[Bus: thread.spent_usd]
  M[Marketplace: award price, routing.paid] --> T[(Thread)]
  B --> T
  T --> C1[costs.cost_label]
  T --> C2[costs.task_cost]
  T --> C3[costs.cost_summary]
  C1 --> H[Home rows: cost, cost_usd]
  C3 --> H2[Home: spend headline]
  C2 --> API1[GET /v1/observe/threads/id/cost]
  C3 --> API2[GET /v1/observe/costs?days=7]
```

- `money()` prints enough digits for sub-cent model costs: `$0.0042`, `$0.024`, `$0.20`, `$1,234.50`.
- `cost_label(thread)`: `"$0.024 · 12% of the $0.20 budget"`; with no spend yet, `"Agreed price $0.02"`
  from the auction award or the router's rate-card price; otherwise empty.
- `task_cost(store, thread)`: walks the thread's messages once and groups cost, tokens and message counts by
  sender. It includes a one-line note that costs are self-reported and that the agreed price is paid in
  simulated credits, so nobody mistakes either for a bill.
- `cost_summary(store, days)`: threads opened or spent on in the window (up to 1,000), with totals and today's
  spend summed from message costs by each message's own time (see `2026-12-21-cost-summary-by-message-time.md`),
  per agent (from message costs), per type of work (from the router's classification), the five costliest, those at 80% or
  more of their budget, and the average per finished task.
- `Home._row` adds `cost` and `cost_usd`; `Home.summary` adds `spend`. The home page appends the label to
  in-progress and finished rows and shows the weekly headline above "Recently finished".

### Interfaces

| Method | Path | Result |
|---|---|---|
| GET | `/v1/observe/threads/{id}/cost` | `{spent_usd, tokens, budget_usd, budget_used, agreed_price_usd, paid_usd, by_agent[], label, note}` |
| GET | `/v1/observe/costs?days=7` | `{total_usd, today_usd, tokens, by_agent[], by_kind[], costliest[], near_or_over_budget[], headline}` |

Both are observer-only.

## Alternatives considered

- **Store per-agent totals on the thread as messages arrive:** faster reads, but a schema-level change to
  the bus's hot path for numbers that are cheap to recompute for one thread.
- **Show only the ledger (paid on approval):** that's the marketplace's simulated payment, not what the
  work cost to produce; showing both, clearly labelled, is more honest.

## Testing

`tests/test_costs.py` (13 tests):
- money formatting at every magnitude;
- per-agent cost and tokens, budget share and agreed price;
- near-budget and over-budget labels, no budget, and nothing spent yet;
- the summary by agent and kind, the costliest tasks, the average, and the time window;
- the near-budget list;
- home rows, the spend headline and both API calls (auth, 404, `days` bounds).

## Risks and follow-ups

- The summary reads each costed thread's messages. That's fine at personal scale; at team scale, per-thread
  rollups should be kept as messages arrive (with the Postgres move).
- Follow-ups: a per-agent cost column on the agents card; monthly budgets per owner with a "waiting on you"
  alert near the limit; plan (task breakdown) parents rolling up their steps' costs, which the planner PR
  already does through `spent_usd`.

Also in this PR: the same one-line `onboard.py` fix for Pylint W1508 as in today's other PRs.
