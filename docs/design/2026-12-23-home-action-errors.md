# Home page: tell the owner when an answer or agent button fails

## Problem

On the owner's home page (`home.html`), four buttons `await api()` with no `catch`:

- **Send answer** (a thread waiting on the owner's reply);
- an agent's **Pause** / **Resume**;
- **Check connection**;
- **New connect link** (Muse and cloud agents).

When the request fails (the thread was answered or closed elsewhere, the agent was removed, a guard
refused, the network dropped), the error becomes an unhandled promise rejection that only the browser
console sees. The page looks as if the click did nothing. For Send answer it is worse: the owner's typed
answer lives only in the textarea, and the next refresh (the 20-second poll, or any other action)
re-renders the "Waiting on you" card and throws it away.

## Change

Each button now shows failures the way the page already does nearby:

- **Pause / Resume** and **New connect link** use `alert(e.message)`, like Approve / Send back,
  "Move to …" and the repeating-task buttons. Pause / Resume still refreshes afterwards, so the card shows
  the real state; New connect link opens no dialog on failure.
- **Check connection** puts the reason in the agent's own check box (styled `.err`), where the check
  results would have gone, and opens the box.
- **Send answer** shows the reason in a `.err` line under the button, like the page's forms, and re-enables
  the button. It does not refresh on failure.

The typed answer is kept in a page-level `DRAFTS` map keyed by thread id. The textarea saves into it as
the owner types and is filled from it on every render, so a failed send, a poll refresh or a refresh
triggered by another button keeps the answer. A successful send deletes the draft.

## Tests

`tests/test_home_action_errors.py` runs the page's whole `<script>` in Node (skipped when `node` is
missing) against a small fake DOM and a fake `fetch` whose action requests fail with the messenger's
`{"error", "message"}` body. It presses each button and checks that the owner sees the server's message,
nothing goes unhandled, and the typed answer survives the failure and a refresh, then clears after a good
send. All three tests fail on the old page.

## Trade-offs and assumptions

- `alert()` is blocking and plain, but it is what the page uses for one-shot list actions today; a toast
  would be a page-wide change.
- Drafts live in memory only: a page reload still loses them. Drafts for threads that stop waiting are
  never pruned; they are a few strings per page load.
- A poll refresh still re-creates the textarea, so focus and cursor position are lost while typing; only
  the text is kept. Skipping refresh while an answer box is focused would be a separate change.
- The error text is whatever `api()` builds; a richer message (for example the field errors #141 adds)
  arrives through `api()` without changes here.
