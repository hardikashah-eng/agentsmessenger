# "By 9am friday" means Friday

Date: 2026-12-24
Area: `plain_ask.py` (the home page's plain-language assign box)

## Problem

The assign box reads a deadline from phrases like "by Friday 5pm". Its pattern only takes the day *before* the time.
When the owner put the day after the time, the most common way to say it, the day was dropped:

| Said on Monday at 7 AM | Read as | Meant |
| --- | --- | --- |
| "send the report by 9am friday" | today 9:00 AM | Friday 9:00 AM |
| "fix it by 5pm on Thursday" | today 5:00 PM | Thursday 5:00 PM |
| "by 9am tomorrow" | today 9:00 AM | tomorrow 9:00 AM |
| "call them by 8 tonight" | 8:00 AM | 8:00 PM |

The task was sent with that deadline, days early. Agents read it on the thread and in handoff notes, and in an
auction a bid whose ETA runs past it is refused as too slow, so agents that could have met the owner's real deadline
were turned away. The preview did say "Due today 9:00 AM", but it quoted only "by 9am", which is easy to miss.

## Change

After a `by <time>` match with no day in front, `_deadline` looks at the words right after it for a day:
`today`, `tonight`, `tomorrow` or a weekday, optionally after a comma or "on" (`DAY_AFTER`). The day found is used
exactly as if it had come first, so the rules that already exist apply unchanged: a weekday whose time has passed
today means next week, "tonight" reads a bare hour as the evening, a time already past "today" sets no deadline.
The preview quotes the whole phrase ("by 9am friday").

The `BY` pattern itself is unchanged.

## Trade-offs and assumptions

- Only a day *directly* after the time counts (a comma or "on" may sit between). "By 5pm, and on Friday send the
  summary" would read Friday; that wording is unusual, and the preview shows what was read.
- "Next friday", "this friday" and dates ("Dec 18") are still not read; they stay in the task text as before.
- A day in front still wins: "by friday 9am" is unchanged, and no second day is looked for after it.

## Tests

`tests/test_plain_ask_day_after_time.py` (pure, no HTTP): weekdays, "on" and commas after the time, today /
tomorrow / tonight after the time, the preview's words, and phrasings that must not change.
