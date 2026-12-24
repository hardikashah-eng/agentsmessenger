# `amsg add` prompts: read typed numbers without crashing

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

The interactive `amsg add` prompts (`wizard._choose` for the kind of agent, `wizard._choose_many` for its
skills) checked `str.isdigit()` and then called `int()`. `isdigit()` is true for characters `int()` can't
read, such as superscripts (`²`, `¹`) and circled numbers (`①`), so a stray keystroke on some keyboards
ended the wizard with a `ValueError` traceback instead of asking again. On Python 3.11+ a very long run of
digits fails the same way, because `int()` refuses strings past `sys.get_int_max_str_digits()`.

The skills prompt also kept repeats: typing `1,1` registered the agent with the description
"Writing and fixing code, Writing and fixing code".

## Change

One helper, `_pick(raw, keys)`, turns a typed answer into an option or `None`. It accepts only
`str.isdecimal()` strings (every such string is one `int()` reads), catches the digit-limit `ValueError`,
and checks the range. `_choose` asks again on `None`; `_choose_many` skips the entry and keeps its
existing fallback to the defaults. `_choose_many` drops repeats and keeps the order typed.

## Trade-offs

- Decimal digits from other scripts (Arabic-Indic `٣`, Devanagari `३`) are accepted as numbers, since
  `int()` reads them and someone typing in those scripts means a number. Rejecting them would be stricter
  but less friendly; nothing downstream sees the raw string.
- Repeats are dropped silently rather than reported; the confirmation line after registration already
  lists what the agent offers.

## Not changed here

The same `isdigit()`-then-`int()` pattern is in `owner.valid_session` (open PR #134 edits that line),
`memory.select_path` (open PR #108 fixes it) and the two `Last-Event-ID` reads in `server.py` (open PRs #39 and #70 have hunks
next to those lines, so editing them would conflict). They are left to those PRs or a follow-up to avoid merge conflicts.
