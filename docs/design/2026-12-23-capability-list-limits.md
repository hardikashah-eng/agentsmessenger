# Capability lists: a count limit and a character rule

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

`AgentCard.capabilities` had no count limit, and its only character rule was "no spaces".

- **Count.** `Store.inbox` binds one SQL variable per capability of the agent reading it
  (`m.to_capability IN (?,?,...)`), plus five more. A card with enough capabilities pushes that query past
  SQLite's variable limit, and from then on every read of that agent's inbox fails with
  `sqlite3.OperationalError: too many SQL variables`. The inbox backs polling, the cloud-agent check-in
  and the SSE stream, so the agent stops getting work, and the server would answer 500 for it (not run here: no FastAPI).
  Reproduced on main at the Bus/Store level with SQLite 3.45.1, whose build allows 250,000 variables:
  249,995 capabilities read fine, 249,996 fail. Registering 250,000 took about a second, through the
  ordinary `Bus.register`. Builds with SQLite's own default (32,766 since 3.32) fail at 32,762; before
  3.32 the default was 999.
- **Characters.** Tabs, line breaks, NUL, escape sequences, non-breaking spaces and zero-width characters
  all got through (`"code\treview"`, `"x\x00y"`, `"esc\x1b[31m"`). A capability is a routing token shown in
  the directory, the CLI and plain-text summaries; those characters make names that look alike but route
  differently, and can break line-based output.

## Fix

In `models.py`:

- `MAX_CAPABILITIES = 64`, set as `max_length` on `AgentCard.capabilities`. A longer list is refused
  (422 over HTTP) on register and on `PUT /v1/me`.
- The capability check also refuses any name that isn't `str.isprintable()`. That covers tabs, line
  breaks, control characters, and Unicode separators and format characters. Ordinary punctuation and non-ASCII
  letters (`café.write`, `data:csv`) still pass.
- `AgentRecord` (what the store reads back) declares `capabilities` again without the limit and overrides
  the validator so it only sorts and de-duplicates. A record saved before this change, with a longer list
  or an odd character, still loads; otherwise one such agent would stop the whole directory from loading.

## Why 64

- It is twice the 32 capability cards (`skills`, `capability_cards.MAX_SKILLS`) an agent may carry, so
  every card-described capability fits, with room for plain ones.
- It matches the 64-character limit on each name and on agent names.
- 64 + 5 = 69 inbox variables, far under even SQLite's pre-3.32 default of 999.
- Nothing in the repo comes close: onboarding presets give at most 8, A2A imports at most 32, and tests and
  examples use a handful.

## Trade-offs and assumptions

- An agent that really offers more than 64 capabilities has to group them (for example `pdf.*` work under
  one capability with tags on its card). That seemed better than a limit near SQLite's, which still
  makes every inbox read slow.
- Records saved earlier aren't trimmed. An agent already over SQLite's limit keeps a broken inbox
  until it updates its card, which now has to fit the limit.
- The character rule applies to agent cards only. An envelope addressed to an odd capability just
  matches nobody, so `Address.capability` is unchanged.

## Follow-ups

- `Store.inbox` could match capabilities with a subquery on the `capabilities` table
  (`IN (SELECT capability FROM capabilities WHERE agent_id = ?)`), using one variable however long the
  list is. That would also fix the inbox of records saved earlier. Open PRs #66 and #148 rewrite that query, so
  this change leaves it alone.

## Tests

`tests/test_capability_limits.py`: a list over the limit is refused; a card at the limit registers and its inbox
reads a capability broadcast; whitespace, control and invisible characters are refused; ordinary names pass;
a record saved with a longer list and a tab still loads through `get_agent` and `list_agents`.
