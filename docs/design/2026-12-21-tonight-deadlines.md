# "By tonight at 9" means 9 PM

Date: 2026-12-21
Area: `plain_ask.py` (the home page's plain-language assign box)

## Problem

The assign box reads deadlines like "by tonight at 9". With an hour and no am/pm, it kept the hour as written, so
"tonight at 9" became 9:00 AM today. Said in the morning, the task got a deadline twelve hours early, and the preview
read "Due today 9:00 AM". Said in the afternoon, 9 AM had already passed, so the phrase was skipped and the task was
sent with no deadline at all, without a word in the preview.

Only a bare hour of 7 or less was already read as the afternoon ("by 5"), and only when no minutes
were given, so "tonight at 9", "tonight 10:30" and "tonight at 11" were all affected.

## Change

When the day word is "tonight" and the time has no am/pm, `_tonight_hour` reads the hour as the evening:

- 1 to 11 become 13:00 to 23:00 ("tonight at 9" is 9 PM).
- 12 and 0 become the midnight that ends today (00:00 tomorrow).
- 13 to 23 (24-hour times) stay as they are.

An explicit am/pm still wins, so "tonight at 9am" is read as written. "By tonight" with no time stays 9 PM.

## Trade-offs and assumptions

- "Tonight at 12" is read as midnight, not noon; noon isn't "tonight".
- If the evening time has already passed ("by tonight at 9" said at 10 PM), no deadline is set, as before. Rolling it
  to tomorrow night would guess at what the owner meant.
- "By 5:30" without "tonight" is still read as 5:30 AM (the afternoon rule only covers a bare hour). That looks wrong
  for a work deadline too, but changing it touches 24-hour readings like "by 07:30", so it's left for its own change.
