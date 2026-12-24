# A task that spent its whole budget reads "used up", not "over"

Date: 2026-12-24. Status: proposed.

## Problem

`costs.cost_label` added "(over)" whenever the budget share was 100% or more. But the guards
(`guards.check_send`) refuse any message whose cost would take a thread past its budget, allowing only
`1e-9` of float slack. So the most a task can normally spend is its budget, and a task that spent exactly
that showed "$0.05 · 100% of the $0.05 budget (over)" on the home page and in the cost summary. The
owner reads that as a guard failure or an overspend when nothing went over. Float sums made it worse:
0.1 + 0.2 against a 0.30 budget also read as over.

## Change

- "(over)" only when `spent_usd > budget_usd + 1e-9`, the same slack the guards use. That still happens
  when spend was recorded before a budget was lowered, or in older data.
- New "(budget used up)" when spend is within that slack of the budget: the task can't spend more, which is
  what the owner needs to know.
- "(near the limit)" from 80% is unchanged.

The slack is a named constant in `costs.py` (`BUDGET_SLACK_USD`) rather than an import from `guards.py`,
because guards keeps it as a literal; sharing one constant is a follow-up.

## Trade-offs

- The label wording changes for at-budget tasks. Anything that matched the literal "(over)" for those tasks
  would now see "(budget used up)"; nothing in the repo or tests does.
- The percentage is still `round(share * 100)`, so 99.6% spent reads "100% … (near the limit)" and 100.4%
  reads "100% … (over)". The tag, not the number, is the source of truth.
- `docs/design/2026-12-12-task-costs.md` still says "(over)" at 100%; left alone because an open PR edits it.
