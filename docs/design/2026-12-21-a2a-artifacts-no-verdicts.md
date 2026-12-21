# A2A tasks: reviewers' verdicts are not artifacts

Status: proposed (draft PR) · Date: 2026-12-21 · Type: bug fix

## Problem

An A2A caller sees a messenger thread as a task (`message/send`, `tasks/get`). `thread_to_task` turned
every `result` envelope in the thread into a task artifact. With verification on (the default), the
reviewer answers the router's review request with a `result` too: `{"verdict": "approve", "notes": ...}`
and text such as "Approved: looks right". So a finished task carried the reviewer's verdict as one of its
outputs, next to the worker's answer.

Callers that combine artifacts get the wrong answer. Our own `A2AProxy` (`task_outcome`) merges every
artifact's data and joins every artifact's text, so a remote messenger asking "add 2 and 3" got
`{"sum": 5, "verdict": "approve", "notes": "...", "issues": []}` and the text `"5\nApproved: ..."`. After a
rejection round, "Rejected: ..." was in there as well.

## Fix

`thread_to_task` leaves out results that answer one of the router's review requests (the requests the
router records in `routing.messages` with `kind: "verification"`). This is the same rule the context pack
already uses to tell work from verdicts ("Reviewers' verdicts live in t.verification; results here are the
work itself"). The verdicts stay in the task's `history`, where they are part of the conversation.

## Trade-offs and assumptions

- A verdict is recognised by `in_reply_to`. Every built-in way to review (SDK `review()`, the MCP
  `review` tool, the `Agent` framework) sets it. A reviewer that posts a bare `result` with no
  `in_reply_to` is still counted as a verdict by the bus, but would still show as an artifact here.
- Drafts that a reviewer rejected stay as artifacts. They are the worker's output; telling the caller
  which one was accepted needs the accepted result's seq in the task metadata (follow-up).
- The extra scan of the thread runs only when the thread had a review request. It reads up to 10,000
  messages, like the rest of `thread_to_task` on main.

## Tests

`tests/test_a2a_task_artifacts.py` (bus level, no HTTP): an approved task's artifacts hold only the work
and `task_outcome` returns the worker's answer alone; a reject-then-approve task leaves out both verdicts;
with verification off every result is still an artifact.
