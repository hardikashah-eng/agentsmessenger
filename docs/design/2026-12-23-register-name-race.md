# Two registrations racing for one name: 409 name_taken, not a 500

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

`Bus.register` checks that a name is free (`store.get_agent(card.name)`) and then inserts the agent.
`Bus.update_card` does the same for a rename. Neither runs under the bus's state lock, and the server's
`POST /v1/agents` and `PUT /v1/me` handlers are plain `def` routes that FastAPI runs on a thread pool.
Two requests for the same name can both pass the check before either inserts. The `UNIQUE` index on
`agents.name` then refuses the second insert, and `sqlite3.IntegrityError` escapes as an HTTP 500 instead of
the documented `409 name_taken`.

This is what happens when two copies of one agent start at once (a restarted process and its old one,
two terminals registering the same name, a supervisor starting replicas). The loser should get a clear
"that name is taken"; a 500 reads as a server fault and tells the caller nothing about what to change.

## Fix

The store turns the database's own refusal into the same error the check gives: in `Store.register_agent`
and `Store.update_card`, an `IntegrityError` on `agents.name` becomes `GuardError("name_taken", ...)`
(status 409, same message as the bus). Any other integrity error is re-raised unchanged. The transaction
has already rolled back by then, so the losing request leaves no agent and no capability rows behind.

The `UNIQUE` index was already the real guarantee; this only reports it properly.

## Why the store, not a lock in the bus

Wrapping `register` / `update_card` in `@_serialized` would also close the window, but:

- It still leaves the 500 for any other path that writes agents without the bus check.
- Several open PRs edit the lines around `Bus.register` and `Bus.update_card` (reserved names, owner
  lock, key rotation, ETA hints). A store-level change keeps clear of all of them.

## Tests

`tests/test_register_name_race.py` (all three fail on main with `sqlite3.IntegrityError`):

- Two threads register the same name; a barrier holds both after the name check, so both reach the insert.
  One wins, the other gets `GuardError(name_taken, 409)`, and only the winner's card is on file.
- Two agents rename to the same new name at once: one wins, the other gets `name_taken`.
- Store level: inserting or renaming onto a taken name raises `name_taken` and rolls back.

## Trade-offs and assumptions

- The store now imports `GuardError` from `guards` (which only imports `models`, so no cycle). The store
  had raised only `ValueError` before; this is its first HTTP-shaped error.
- Detection reads SQLite's message (`UNIQUE constraint failed: agents.name`), which has been stable for
  years; if it ever changed, the error would surface as before (a 500), not be misreported.
- A name equal to another agent's *id* is still only caught by the bus check (the index covers names, not
  ids); that window stays as it is.
