# Slack cards: a decision that waits on the owner again gets a new card

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`SlackCards._run` posts a card for each decision waiting on the owner, keyed like the notifier
(`thread:question:seq`, `thread:approve:result_seq`), and closes an open card once its key stops waiting.
It skipped every key that had **any** card, closed ones included. Two everyday flows bring a key back
after its card closed:

- **A question during the owner's review.** A result waits for the owner's approval (`verifying`,
  verifier `human`); the worker asks the owner something (`ask_human`), so the thread goes to
  `waiting_human` and the approval card closes. Once the owner answers, `Bus._return_to_review` puts the
  thread back in `verifying` with the same `result_seq`.
- **Pause and resume.** Pausing a thread that waits on a question or an approval closes its card;
  `human_pause_thread(..., False)` restores the same question or review.

In both, the decision waited on the owner again but no card was posted: Slack showed only the old card,
"Closed: ... no longer waits on you", with no buttons, and `POST /v1/observe/slack/run` reported
`waiting: 1, posted: 0`. The notifier, by contrast, forgets items that stop waiting and sends a new digest
when they come back.

## Change

- `_run` counts only open and decided cards as standing for their key. A live key whose only cards are
  closed gets a new card (new id, new Slack message); the old card stays closed, so a tap on it still
  records nothing.
- `_run` now reads what waits (`waiting()`) under the card lock. Before, a click that closed a card could
  land between that read and the lock; with closed cards no longer blocking a key, that would post a card
  for a decision that had just stopped waiting. Lock order is unchanged (card lock, then the store lock),
  the same as `handle`.

## Trade-offs and assumptions

- **New card, not a reopened one.** Editing the old message back to open would keep one card per key, but
  `chat.update` sends no notification, the message may be far up the channel or deleted, and its closed
  state may already be what the owner saw. A new post notifies like the first one did.
- **Decided cards still block.** A decision recorded in Slack ends that wait (an answer moves the thread on,
  an approval closes it, a send-back waits for a new result with a new seq), so a decided key isn't expected
  to come back. Keeping them blocking avoids a duplicate card if one ever does.
- Each pause and resume can add a card to the channel. Pausing is an owner action, so this follows what
  they did.

## Tests

`tests/test_slack_card_returns.py` (bus level, no HTTP): the approval card comes back after a question
asked during the review is answered, and can approve the work while the old card can't; the approval and
question cards come back after pause and resume. Those three fail on main. Two guards pass on both: a
decision still waiting gets one card, and a decided card is not posted again.
