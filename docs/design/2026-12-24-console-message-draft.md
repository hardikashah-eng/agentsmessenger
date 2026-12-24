# Console: a "Message as human" draft survives refreshes

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

The console (`viewer.html`) rebuilds the open thread from scratch on every refresh: each live update (any message
anywhere on the messenger), the 15-second poll, and every button (Pause, Reassign, a click on a thread). The
"Message as human" / "Your answer" box at the bottom was created empty each time. The poll skips a refresh only
while that box has focus, so a draft survived only as long as the caret stayed in it. Clicking elsewhere to read
the thread, select text to quote, or press another button let the next refresh wipe what the owner had typed, with
no sign that it was gone. Switching to another thread and back lost it too.

Reproduced on main by running the page's script in Node with a small fake DOM: type a draft, move the focus away,
let the poll fire, and the box is empty.

## Change

- A page-level `sayDrafts` map (thread id → text).
- `renderThread` calls `keepSayDraft()` before it clears the thread box. That reads the box on screen (the page
  remembers it and its thread in `sayBox` / `sayFor`) and saves its text, or drops the entry when the box is empty.
- The rebuilt box is remembered the same way and filled from the map.

Reading the box at rebuild time, instead of saving on each keystroke, means the existing send handler needs no
change: it empties the box after a successful send, so the next rebuild drops the draft, and a failed send leaves
the text in the box, so it is kept. No server change.

## Trade-offs and assumptions

- Drafts live in page memory only: reloading the page still loses them. `localStorage` would keep owner-written
  text across sessions on a shared machine; not worth it here.
- The caret position isn't restored; the refresh already skips while the box has focus, so the owner is never
  typing into a box that gets rebuilt.
- A draft is kept per thread, so a draft for one thread is never shown under another.

## Limits and follow-ups

- Open PR #210 does the same for the console's review-note box (and the home page's), and open PR #140 makes a
  failed send alert the owner; both touch nearby lines and merge cleanly with this change.

## Tests

`tests/test_console_message_draft.py` runs the console's whole script in Node (skipped without `node`): a draft
survives a refresh after the focus leaves the box, isn't shown on another thread, comes back on its own thread, is
what Send posts, and is gone after a successful send. Both tests fail on main.
