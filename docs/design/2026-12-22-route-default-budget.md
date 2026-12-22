# Routing ranks against the budget the thread will get

Status: proposed (draft PR) · Date: 2026-12-22

## Problem

A new request sent to a capability (or to nobody) is routed by `plan_route`, which drops agents whose
price is over the budget. It used `env.budget_usd`, the budget the sender typed. When the sender gives
none, that is `None`, so nothing is dropped. The thread is then created with the default thread budget
(`GuardConfig.default_thread_budget_usd`, $5.00). So an agent priced $9 could win the route and start a
thread it can't finish within its own budget: its result would be refused as over budget, the work times
out or fails over, and the owner pays for the round trip.

## Change

`plan_route` ranks with the effective budget: the one the request gives, or else the default thread
budget, the same rule `Bus.send` uses when it creates the thread. With the default set to `None`
(no default budget), nothing changes.

Because `/v1/route/preview` and the plain-ask preview go through `plan_route`, they now show the same
pick a real send would make.

## Trade-offs and assumptions

- A request with no budget, whose only matching agents all cost more than the default budget, is now
  refused up front (404 "no available agent ... within budget") instead of being routed to an agent that
  can't finish it. The sender can give a larger `budget_usd`.
- The rule is duplicated in `Bus.send` and `plan_route` rather than moved into one helper, to keep the
  change small and out of the `bus.py` hunks of open PRs.

## Not changed (follow-ups)

- `reroute` ranks without any budget (PR #84 covers that).
- `plain_ask._direct_plan` (owner names an agent) still checks only a budget typed in the ask.
