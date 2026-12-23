# Capability ids: no trailing `-` after the 64-character cut

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

`capability_cards.capability_id` turns an A2A skill id into a capability name: runs of characters
outside `A-Za-z0-9._-` become `-`, `-` is trimmed from both ends, and the result is cut to 64
characters. The trim ran before the cut, so when the cut fell just after a replaced space the id
kept a trailing dash. A remote card with the skill id `"a" * 63 + " summarize"` registered the
capability `aaa…a-` (64 characters). That id is what the directory, the "good at" list on the home
page and our re-exported A2A Agent Card show, and what a sender has to type to address the capability.

## Change

Trim `-` again after the cut. Ids of 64 characters or fewer, and leading dashes, come out as before.

## Trade-offs and assumptions

- Only the cut case changes: an id that used to end in `-` now ends one character earlier. Agents
  already registered keep their stored capability until they are added again; nothing is migrated.
- Two long ids that differ only after character 63 still collapse to one capability, as two ids
  that differ after character 64 already did; the second skill is dropped as a duplicate.
- `AgentCard` still accepts a capability that ends in `-` when an agent registers it directly; this
  change is only about ids we derive from remote cards.
