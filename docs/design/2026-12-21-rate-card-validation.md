# Rate cards hold real prices

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

An agent's rate card (`AgentCard.rates`) sets its price per capability or type of work. Instant awards, the
default, rank agents by price per expected approved result and pay that price on approval. Nothing checked the
prices, and any agent can change its own card with `PUT /v1/agents/me`:

- **A negative rate wins every request.** With `{"code.task": -50}`, the agent's value is negative, so it beats
  every honest agent, passes every budget check, and on approval the ledger moves $50 from the worker to the
  requester. Bids already refuse negative prices (`submit_bid`); rate cards did not.
- **An infinite or NaN rate breaks the directory.** FastAPI reads request bodies with Python's `json` module,
  which accepts `Infinity` and `NaN`. Pydantic then saves the card with the bad price as `null`. Reading that row
  back fails validation, so `register` returns a 500 after the row is already written, and from then on every
  `list_agents` call fails: routing, reviewer selection, the home page and the directory all stop working.

Reproduction on `main` (bus level): register `honest` at $0.02 and `gamer` at $-50 for `code.task`; a request to
`code.task` with a $1 budget is assigned to `gamer` at price $-50. Registering a card with
`"rates": {"code.task": Infinity}` raises `ValidationError` from `store.get_agent`, and `list_agents` raises too.

## Change

- `AgentCard` refuses rates that are not finite numbers of 0 or more (422 through the API), naming the keys.
- `AgentRecord` overrides that check for rows read from the database: it drops unusable entries instead of
  failing, so a directory already holding a bad row loads again. With the entry gone, `rate_for` falls back to
  the agent's next rate or its cost hint.
- One helper, `usable_price`, decides what counts as a price.

## Trade-offs and assumptions

- Dropping bad saved rates is silent. The alternative, failing loudly, is what broke the directory. The agent
  owner sees the rate missing on the card and can set it again.
- A rate of 0 stays valid (free agents, local models).
- No upper bound: a very high rate is a real, if unwise, price, and budgets already cap it.
- Only rate values are checked. Rate keys are free text matched against capabilities and work types, as before.

## Tests

`tests/test_rate_card_validation.py`: negative, infinite and NaN rates are refused (also from JSON with
`Infinity`); zero and positive rates still work; an agent can't update itself to a negative rate and routing
picks the honest agent; rows saved before the check load with the bad entries dropped and don't win the work.
