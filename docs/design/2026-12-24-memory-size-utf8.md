# Memory size limit: count a value as it is stored

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

Memory values may be up to 64 KB of JSON (`MAX_MEMORY_BYTES`, docs/memory.md). `MemoryMixin.remember`
measured a value with `json.dumps(value)`, whose defaults are not the form the value is stored and served in:

- **`ensure_ascii=True`** writes every non-ASCII character as an escape. A Chinese, Japanese or Hindi character
  counts 6 bytes instead of its 3 in UTF-8, and an emoji 12 instead of 4.
- **`", "` and `": "` separators** add 2 bytes per list item or object entry.

The store keeps values with pydantic's `model_dump_json` (compact JSON, UTF-8), and the API serves them the
same way. So, on main:

- 18,000 Chinese characters (54 KB stored) are refused with `413 memory_too_large`, "value is 108002 bytes";
- 10,000 emoji (40 KB stored) are refused as 120 KB;
- a 4,500-entry object (62 KB stored) is refused as 71 KB;
- the size in the error message is up to 3 times what the owner would measure.

An owner writing in anything but English gets about half the documented limit, with a number that doesn't
match their data.

## Change

`memory.value_bytes(value)` measures compact JSON (`separators=(",", ":")`, `ensure_ascii=False`) encoded
as UTF-8, the form the store keeps. `remember` uses it for the limit check and the error message. ASCII-only
strings measure the same as before, so the limit for English text is unchanged.

Lone surrogates (possible when a body's JSON has an unpaired `\ud800` escape) are counted with
`surrogatepass`, 3 bytes each, so the size check itself never raises.

## Trade-offs and assumptions

- The limit stays 64 KB; it now means 64 KB as stored. Values that were refused for their escaped size are
  now accepted, so the largest stored value is unchanged but non-English values can use all of it.
- `default=str` is kept from the old check, so a value pydantic accepts but `json` can't encode still gets
  a size rather than a 500.
- A value with lone surrogates passes the size check but still fails when the store serialises it (pydantic
  refuses surrogates). That is a separate, existing problem, left as a follow-up.
- The helper sits at the end of `memory.py` so it doesn't touch the lines open PR #108 changes.

## Tests

`tests/test_memory_value_size.py` (bus level, no HTTP): Chinese text, emoji and a large object under the
limit are kept and read back; a value over the limit reports its stored size; the ASCII limit is exactly
64 KB as before; a lone surrogate is counted, not raised. The first four fail on main.
