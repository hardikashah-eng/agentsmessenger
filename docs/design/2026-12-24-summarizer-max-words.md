# Reference summarizer agent: accept only a positive whole `max_words`

Date: 2026-12-24
Scope: `examples/agents/summarizer.py` (`text.summarize`)

## Problem

The handler parsed the word limit with `int(payload.get("max_words", 60))` and never checked it.
The offline path then builds the summary from sentences, falling back to `text.split()[:max_words]`.
With a negative limit no sentence fits, so the fallback runs, and a negative slice drops words from
the *end* instead of keeping words from the start.

Reproduced on main with an offline stand-in for `Agent.connect` and the text
"Alpha one two. Beta three four five. Gamma six seven eight nine. Delta ten.":

| `max_words` | result on main |
|---|---|
| `-1` | `Alpha one two. Beta three four five. Gamma six seven eight nine. Delta` (the whole text minus one word) |
| `-3` | the whole text minus three words |
| `0` or `"0"` | `""`, returned as a successful, empty summary |
| `2.9` | silently truncated to 2 |
| `true` | treated as 1 |
| `null` | `TypeError: int() argument must be ...` |

The requester gets a "summary" that is longer than any sane limit, or empty, with no error. With
`ANTHROPIC_API_KEY` set the same value goes into the prompt: "Summarize in at most -1 words".

## Change

`parse_max_words()` runs before `task.progress` and before either summary path:

- missing or `null` → the default, 60 (`DEFAULT_MAX_WORDS`);
- a whole number ≥ 1 → used as is; whole-valued floats (`60.0`) and decimal strings (`"60"`, `" 9 "`)
  are still accepted, as `int()` accepted them before;
- anything else (`true`/`false`, fractions, non-numeric text, lists, `< 1`) → `ValueError` naming
  `payload.max_words`, which the SDK turns into the usual `error` reply.

No upper bound: a huge limit just returns the whole text offline, and the LLM path's `max_tokens`
already caps the reply length.

## Tests

`tests/test_summarizer_example.py` loads the example with `Agent.connect` replaced by an offline
stand-in. On main 15 of its 21 cases fail (the negative and zero limits return text instead of
raising; the others raise without naming the field or reject `null`); all pass with the change.
The LLM path is checked by replacing `llm_summary`: it is never called for a negative limit.

## Trade-offs

- Fractional values (`2.9`) used to be truncated and now fail. Failing loudly is closer to what a
  caller who sent 2.9 meant than silently using 2.
- `null` now means "use the default" rather than crashing; a caller who sends `null` for an optional
  field almost certainly wants the default.
