# Reserved agent names: no agent can take "human" or "system"

Status: proposed (draft PR) · Date: 2026-12-21 · Kind: bug fix

## Problem

The messenger uses the strings `human` and `system` as the sender ids of the observer and of its own
notices, and shows them as "you" and "messenger" in cost reports and the home page. Agent refs are looked
up by id *or* name (`Store.get_agent`: `WHERE id=? OR name=?`), and `Bus.register` only checked that a
name was unused by another agent. So an agent could register as `human` or `system` (or rename itself to
one with its own token), and then:

- an envelope addressed to `{"agent": "human"}`, which on a clean messenger is refused with "no agent
  'human'", was quietly delivered to that agent's inbox, and it joined the thread;
- context packs, which other agents read, list it as `human` or `system` in participants, owner and
  reviewer lines, the same label the real observer and the messenger's notices get there;
- the viewer shows an agent called `system` with the same label as the router's notices, and the home page
  and cost report would show an agent called `you` as the observer.

Permission checks compare ids (`verifier == HUMAN`, `sender_kind`), and agent ids start `agt_`, so this is
not a privilege escalation; it is impersonation and capture of messages meant for the observer.

## Change

`Bus.RESERVED_NAMES = {"human", "system", "you", "messenger"}`. `Bus.register` refuses those names, and
`Bus.update_card` refuses a rename to one, with `422 reserved_name`. Every way of adding an agent (the
register endpoint, the onboarding wizard, OAuth consent) goes through `Bus.register`, so the check sits
there once, not in each caller.

## Trade-offs and assumptions

- The check is in the bus, not a pydantic validator on `AgentCard`, because `AgentRecord` is built from
  stored cards: a validator would make any existing agent with such a name fail to load.
- An agent that already holds a reserved name keeps it and can still update its card; it can rename away
  from it. The observer can remove and re-add it under a new name. There is no migration.
- "you" and "messenger" are display labels, not ids; reserving them is a judgment call to keep the home
  page and cost report unambiguous. Dropping them is a one-line change.
- Names are already limited to lowercase by the card pattern, so no case variants are needed.

## Tests

`tests/test_reserved_names.py` (bus level): registration of each reserved name is refused; an envelope to
`human` is refused rather than delivered to a squatter; a rename to `system` is refused; an agent that
already holds a reserved name can still update its card and rename away. Six of the seven fail on main.

## Follow-ups

- Names that look like agent ids (`agt_…`) are allowed; `name_taken` already stops copying an existing id,
  so this is cosmetic, but reserving the `agt_` prefix would remove the ambiguity entirely.
