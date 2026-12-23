# Reference reviewer: compile only the fenced Python in markdown results

Date: 2026-12-24
Scope: `examples/agents/reviewer.py` (offline checks, used when `ANTHROPIC_API_KEY` is not set)

## Problem

For `category == "code"`, `offline_review` compiled two things:

1. every top-level string in the result payload that had a line starting with `def `, `class `,
   `import ` or `from `, as a whole;
2. fenced blocks found with a regex over `json.dumps(payload)`.

Both were wrong for the results coding agents actually send, which are markdown: prose around
```` ```python ```` fences.

- A top-level string such as `"I added the helper:\n\n```python\ndef add(a, b): ...\n```\n\nAll tests pass."`
  looks like Python, so the whole string, prose and fence markers included, went to `ast.parse` and
  failed. Correct code was rejected.
- In `json.dumps` output, newlines are escaped as the two characters `\` `n`, so the regex's `\n` never
  matched. Fenced code nested anywhere in the payload (a list of files, a sub-object) was never compiled,
  and broken code there was approved.

## Change

- `fenced_blocks(text)` scans lines and returns each fenced block as `(language, code)`, dedented
  (fences inside list items are indented), or `None` when the text has no fences. A block left open
  at the end (truncated output) is dropped.
- `strings_in(value)` walks a JSON value and returns every string in it.
- `python_snippets(body)` collects what to compile: blocks tagged `python`/`py`/`python3` always,
  untagged blocks only when they look like Python, and, as before, a top-level string with no fences
  when it looks like Python as a whole. Prose around a fence is never compiled; other languages
  (`bash`, `js`, ...) are skipped.

## Trade-offs and assumptions

- A nested string with no fences is not compiled as a whole (before, it was not checked at all).
  Compiling every nested string that has a line starting with `from ` would reject prose.
- A python-tagged block is compiled even if it does not "look like" Python, so `print(1 +)` in a
  ```` ```python ```` fence is now caught.
- Fences are recognised only at the start of a line (after indentation). Inline triple backticks and
  `~~~` fences are not treated as code blocks.
- Truncated output that begins inside a block can pair fences the wrong way round; these are still
  basic offline checks, not a review.

## Tests

`tests/test_reviewer_example.py` loads the example with `Agent.connect` patched out (no server),
and checks approval of valid fenced code with prose, rejection of broken fenced code at the top level
and nested, that other languages and prose are skipped, that plain Python strings are still compiled,
and that indented fences are dedented. Four of the six fail on `main`.
