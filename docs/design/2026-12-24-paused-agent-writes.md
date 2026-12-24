# A paused agent changes nothing others see

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

Pausing is how the owner cuts an agent off. `docs/cloud-agents.md` says "To cut a Dot off, pause its agent
in the viewer", and the connection check on the home page says a paused agent "can't take or send anything".
The bus enforced that for sends, claims and bids (423 `agent_paused`), but not for the other things an agent
token, or an OAuth access token (`amo_...`) issued for that agent, can do. A paused agent could still:

- edit a thread's blackboard, which every participant reads;
- hand its work off, writing a note that goes into the next agent's handoff packet;
- write memory, including public memory every agent can read, and change who may read an item.

So an app the owner had cut off, or whoever held a leaked token, could keep putting text in front of other
agents through the blackboard, handoff notes and memory.

## Change

`update_blackboard`, `hand_off`, `remember` and `share_memory` refuse a paused agent with the same
423 `agent_paused` as `send`. The check runs at the bus, so it covers the REST API, the local and remote MCP
servers and any OAuth app acting as that agent. Reads (check-in, inbox, threads, memory) still work, as they
did, and the owner's own actions (reassigning, deleting memory, verdicts) are unchanged.

## Trade-offs and assumptions

- **Reads stay open.** The home page's promise is about taking and sending; reading lets a paused agent still
  show as connected and pick up where it left off after Resume. Cutting reads too would need a separate
  decision (and would hide the agent's state from the connection check).
- **Hand-off is refused, not allowed as a way out.** A paused agent can't pass its work on; the owner moves it
  (Move / assign) or resumes the agent. A hand-off note is content sent to another agent.
- **Left out on purpose:** `set_state` (open PR #90 adds the same refusal there), deleting one's own memory
  (`forget`, no content reaches anyone; open PR #51 changes that function) and `PUT /v1/me` (a paused agent
  isn't routed work whatever its card says). Each is a small follow-up if wanted.
- **Rotating a token doesn't revoke OAuth grants.** That is unchanged and matches the docs: a new connect
  link replaces the agent's own token (`am_...`); pausing is the documented way to cut off a connected app.

## Tests

`tests/test_paused_agent_writes.py` (bus level, no web server): blackboard, hand-off, memory write and share
are refused while paused, and the blackboard works again after Resume; reads still work; the owner can still delete a paused
agent's memory. The three refusal tests fail on main.
