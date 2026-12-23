# Memory tags: short labels, not a side channel past the value limit

Status: proposed (draft PR) · Date: 2026-12-23 · Type: bug fix

## Problem

`MemoryWrite.tags` allowed at most 16 tags but put no limit on each tag. Every other field that rides in a memory
stub is bounded (`key` 128, `summary` 280) and the value is capped at 64 KB, but a tag could be any length.

Tags are shown wherever stubs are, which is the point of stubs being cheap: `GET /v1/memory` listings, deliveries
that reference memory, and thread context packs. They are not counted in `tokens`, which estimates the value only.
So any agent could write a "tiny" public or thread-shared item (value `"tiny"`, `tokens: 1`) with 16 tags of
100,000 characters each. On `main` that write is accepted, and then:

- every other agent's memory listing carries 1.6 MB of tags for that one item;
- a reader's context pack asked for `max_tokens=500` comes back at about 400,000 tokens, because the memory
  stubs it must include carry the tags;
- the 64 KB value limit (`413 memory_too_large`) is bypassed: content can be stored in tags instead.

## Goal

A memory write's tags are short labels. The stub of any item stays small, so listings and context packs keep the
size the docs promise.

## Design

`MemoryWrite.tags` items are `Annotated[str, Field(max_length=MAX_TAG_CHARS)]`, with `MAX_TAG_CHARS = 64` in
`models.py`. A longer tag is refused with the usual validation error (`422` over HTTP, with `loc` pointing at the
tag). The limit shows in the OpenAPI schema (`maxLength` on the array items). 16 tags × 64 characters keeps a
stub's tags around 1 KB.

Only the write model changes. `MemoryItem` / `MemoryStub` (what is stored and returned) keep accepting any tag
length, so items written before the fix still load and list.

## Alternatives

- Clip long tags, as `SkillCard` does for its tags: tags are matched exactly by `GET /v1/memory?tag=`, so a
  silently shortened tag would stop matching what the writer sends. Refusing is clearer.
- Count tags in the 64 KB size check: still lets one item put 64 KB into every stub, which defeats stubs.
- Validate in `memory.py`: that module has several open PRs, and the model is where the other field limits live.

## Testing

`tests/test_memory_tag_length.py` (bus level, no HTTP): a 65-character tag and the 1.6 MB case are refused; 16
tags of 64 characters still work, another agent's listing stays under 2 KB and its context pack fits
`max_tokens=1500`; an item stored with long tags before the fix still lists and reads. The two refusal tests fail on
`main`.

## Risks, trade-offs and assumptions

- Assumes no client sends tags longer than 64 characters. The code in this repo never writes memory tags itself;
  a client that did now gets a 422 instead of a silent accept.
- 64 is a judgement call: it matches the capability and skill id limits. Raising it later is backward compatible.
- Rewriting an older item that already has long tags needs shorter tags.
- Empty tags are still accepted, to keep this change to the size bug.

## Follow-ups

- `memory_refs` entries, `artifacts` and `AgentCard.description` are also unbounded strings or lists that reach
  other agents; they could get similar limits.
- Purge or cap memory tombstones, which do not count toward the 1,000 items per agent.
