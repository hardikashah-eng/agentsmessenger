# Finite cost and ETA hints on agent cards

Date: 2026-12-21

## Problem

`AgentCard.cost_hint_usd` and `AgentCard.eta_hint_s` were declared `Field(None, ge=0)`. Pydantic rejects
NaN there (the `ge` check fails) but accepts infinity, and FastAPI parses request bodies with `json.loads`,
which reads the `Infinity` literal. So `POST /v1/agents` with `"cost_hint_usd": Infinity` succeeded, and:

- The store saves cards with `model_dump_json()`, which writes infinity as `null`. The agent's hint was
  silently lost: it read back as "no hint", not "very expensive".
- If an infinite (or NaN) cost reaches `score_candidates` in memory, `top` becomes infinite, every other
  agent's cost part becomes `1 - c / inf * 0.9 = 1.0` (cost stops mattering), and the infinite agent's own
  part is `inf / inf = NaN`. Its score is NaN, so `sort()` order is undefined and the reviewer the router
  picks is down to chance. The NaN also went out in the candidate list, which strict JSON cannot carry.

The "Add agent" form (`OnboardBody.cost_hint_usd`) had no constraint at all, so a bad price there failed
only when `AgentCard(**c)` was built outside the endpoint's `try`, as a 500.

## Change

- `AgentCard.cost_hint_usd` and `eta_hint_s`: `Field(None, ge=0, allow_inf_nan=False)`. Infinity and NaN
  are refused with a 422 at registration, like negative values already were.
- `OnboardBody.cost_hint_usd`: the same constraint, so the form answers 422 instead of 500.
- `router.known_cost(agent)`: the cost hint if it is a finite number of 0 or more, else `None`.
  `score_candidates` uses it for `top`, the budget check, the cost part and the `cost_hint_usd` it reports,
  so a hint that slipped past validation counts as unknown (0.5) instead of poisoning every score.

## Trade-offs

- A non-finite hint that reaches the router is treated as unknown, not as "infinitely expensive". Treating
  infinity as "never affordable" would keep the old budget skip, but NaN has no such reading, and with the
  card validated neither value should arrive; "unknown" is the one rule that covers both.
- Cards saved before this change already hold `null` for an infinite hint, so nothing needs migrating and
  loading old rows cannot fail on these fields.
- `rates` prices are left to the rate-card validation change (PR #54); this change does not touch them.
