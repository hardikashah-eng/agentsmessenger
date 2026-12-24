# Review notes survive the page's own refreshes

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

Both owner pages build their review controls from scratch every time they refresh:

- **Home page** (`home.html`), "Waiting on you": a result waiting for approval has a note box ("Optional note (what
  to fix, or why it's good)") and Approve / Send back. The list is re-rendered by the 20-second poll, by live
  updates while focus is elsewhere, and after every other button.
- **Console** (`viewer.html`), the open thread's Verification box: "Notes for the worker (optional)" with Approve /
  Reject. The open thread is rebuilt on every live update (every message anywhere on the messenger) and by the
  15-second poll. The poll skips a refresh only while the "Message as human" box has focus.

Each rebuild created the note box empty. A note the owner was typing disappeared, and on the home page the focus
left the box, so the next keystrokes went nowhere. If the owner then pressed Send back / Reject, the worker got the
work back with no note at all ("rejected the result: no notes"), and the owner had no sign that the note was lost.
On the console, with agents active, live updates arrive every few seconds, so a note of any length was hard to type.

Reproduced on main by running each page's script in Node with a small fake DOM: type a note, refresh, and the box is
empty; Send back posts `{"verdict": "reject", "notes": ""}`.

## Change

- **Home page.** A page-level `NOTES` map (thread id → text). The note box is filled from it on every render and
  saves into it as the owner types. The box carries a `data-key`, so `refresh()`'s existing focus restore puts the
  focus back in it. A decision that the server accepts clears its note; a refused one keeps it. Notes for threads
  that no longer wait for approval are dropped when the list renders, so a later result starts with an empty box.
- **Console.** A `reviewNotes` map keyed by thread and result (`<thread id>:<result_seq>`), so the box keeps its
  text across rebuilds and a new result starts empty. The box gets the id `review-notes`, and the live-update /
  poll refresh skips while it has focus, as it already does for "Message as human".

No server change.

## Trade-offs and assumptions

- Notes live in page memory only: reloading the page still loses them. Keeping them in `localStorage` would carry
  owner-written text across sessions on a shared machine; not worth it for a short note.
- Home page: the 20-second poll still re-renders while the owner types; the text and the focus come back, and the
  browser puts the caret at the end of the restored text. Skipping the poll while any field has focus would also
  freeze the rest of the page, so it was left as is (live updates already skip while a field has focus).
- Console: while the note box has focus the console doesn't refresh, so the open thread can be a few seconds stale
  until the owner leaves the box. This is the same rule the "Message as human" box already has.
- The home page keys a note by thread id only, because its summary row carries no result number. Clearing on a
  successful decision and pruning threads that stop waiting covers the case of a new result.

## Limits and follow-ups

- The "Your answer" box for an agent's question on the home page has the same problem; open PR #142 keeps that
  text in its own `DRAFTS` map, so this change leaves it alone.
- The console's "Message as human" box keeps its text only while it has focus; a refresh after the owner clicks
  elsewhere still clears it.

## Tests

`tests/test_review_notes_survive_refresh.py` runs each page's whole script in Node (skipped without `node`):

- home: a typed note survives a refresh with the focus back in the box, Send back sends it, and the next result's
  box starts empty;
- console: the note survives a rebuild of the open thread, a new result starts empty, and the poll does not
  refresh while the box has focus (and does once it doesn't).

Both tests fail on main.
