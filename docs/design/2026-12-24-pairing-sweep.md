# Keep other agents' expired connect links when making a new one

## Problem

`Store.save_pairing()` cleared out every expired connect link in the database, not just the
caller's own. The home check (`Home.check`) uses `pending_pairing()` to tell an owner what
happened to an agent that has never connected:

- link still valid: "Waiting for the agent to use its connect link."
- link expired: "The connect link expired before it was used." with the fix "Click 'New connect link'".
- no link row at all: "Hasn't connected yet." with the fix "Finish the setup steps".

So making a connect link for agent B silently deleted agent A's expired link, and A's card
switched from "link expired, make a new one" to "Hasn't connected yet, finish the setup
steps". That points the owner at the wrong fix and hides that the link ran out.

## Change

The sweep in `save_pairing()` now removes:

- every link of the agent being paired (unchanged: one link per agent), and
- expired links of agents that are not waiting on a link any more: agents that have
  checked in (`last_seen` set) or no longer exist.

An agent that never connected keeps its one expired row until it gets a new link or
connects. `take_pairing()` already rejects expired codes, so keeping the row gives no access.

## Trade-offs and assumptions

- The table stays bounded: at most one row per never-connected agent, since each new link
  for an agent replaces its old one and `take_pairing()` deletes a used code.
- The sweep runs a sub-select on `agents`; it only runs when an owner makes a connect link,
  which is rare, so no index was added.
- Only `store.py` changes; the home check wording is untouched.

## Not changed (noted)

`oauth_tokens` keeps expired access tokens forever and has no index on `agent_id`, while
`oauth_status()` scans it per agent on each home check. Deleting expired rows naively would
flip `oauth_status()["ever"]` and change the "sign-in has expired" warning, so it needs its
own design (keep the newest row per agent and kind, add an index).
