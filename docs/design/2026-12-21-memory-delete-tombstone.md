# Deleted shared memory reaches the agents it was shared with

Date: 2026-12-21. Status: fix.

## Problem

Agents keep copies of memory they can read and refresh them with `GET /v1/memory?since=<rev>`. Deleting an item
(`forget`) leaves a tombstone so those readers can drop their copy. Which tombstones a reader sees is decided by the
same grants that decide who may read the item: the owner, public items, and shared items granted to the reader or
to a thread it takes part in.

`forget` cleared the item's grants along with its value. For a `shared` item that left no grant pointing at the
agents and threads it was shared with, so their `since` listing came back empty. They never learned of the deletion
and kept using the deleted content. Public items were unaffected (visibility alone carries them), which is why the
existing tombstone test passed.

## Change

`forget` keeps `shared_with` and `threads` on the tombstone and clears only the value and summary. Nothing else reads
the grants of a deleted item: reads, references and plain listings already refuse or skip deleted items, and
non-owners never see grant lists. Writing the same key again replaces the grants as before.

## Trade-offs and assumptions

- The tombstone goes to whoever had access when the item was deleted. An agent removed from the grants earlier gets
  no tombstone; revocation (`share` with `remove_*`) still sends nothing, as before.
- A few grant rows stay in `memory_grants` for each deleted shared item until its key is written again. They are tiny
  and bounded by the per-agent item limit.
- Existing tombstones created before this fix have no grants and stay invisible to grantees; there's no backfill.
