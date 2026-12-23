# Behaviour badges at their documented boundaries

Date: 2026-12-23 · Status: draft PR

## Problem

`docs/marketplace.md` defines the behaviour badges in plain thresholds: `#late`, `#token-heavy` and
`#over-budget` when "a third or more" of an agent's recent jobs miss, `#expensive` at "at least 1.5×" and
`#budget` at "at most 2/3" of what others charge. `MarketMixin.traits` used decimal cut-offs instead
(`on-time rate <= 0.66`, `share >= 0.34`, `ratio >= 1.5`, `ratio <= 0.67`). Exactly one third is 0.333...,
so one bad job out of three, the commonest case because a badge needs only three jobs, earned no badge.
Floating point also put some exact 1.5× prices just below the line (0.30 / 0.20 is 1.4999999999999998).

## Design

- Count shares in whole numbers: `3 * misses >= jobs` for "a third or more", `5 * late <= jobs` for the
  "at least 80% on time" side of `#on-time` (unchanged in effect).
- Price ratios keep floats with a 1e-9 tolerance, so exact 1.5× is `#expensive` and anything above 2/3
  is no longer `#budget` (the old 0.67 let 0.667-0.67 through).
- No schema, API or data change: badges are recomputed from the last 20 delivery records on each read.

## Testing

`tests/test_badge_boundaries.py` writes delivery records straight to the store and reads `Bus.traits`:
1 late, token-heavy or over-budget job in 3 now earns the badge; 1 in 5 does not, and 4 of 5 on time is
still `#on-time`; $0.30 against $0.20 is `#expensive`. The four boundary tests fail on main.

## Trade-offs

- Agents with exactly one miss in three now carry a warning badge, which nudges routing only through
  what people read (badges don't enter the ranking formula). That is what the docs promise.
- The tolerance is absolute, not relative; prices are dollars per request, so 1e-9 is far below any
  real difference.
