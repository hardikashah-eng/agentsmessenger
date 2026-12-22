# Task breakdown: split on "next", "finally" and "afterwards" only at a clause break

Date: 2026-12-22. Status: proposed.

## Problem

With "Split into steps" ticked, the home page sends the ask to `POST /v1/observe/plans`, and the planner
splits prose on connector words (`planner.THEN`). The pattern accepted any of "then", "after that",
"afterwards", "finally" and "next" after plain whitespace, so ordinary single tasks were cut mid-sentence:

| Ask | Steps on main |
| --- | --- |
| Write a summary of the next quarter plan | "Write a summary of the", "Quarter plan" |
| Our team finally shipped the feature, write release notes for it | "Our team", "Shipped the feature, write release notes for it" |
| Explain what happened afterwards in the story | "Explain what happened", "In the story" |

Both halves have two words or more, so the splitter's only guard passed. The plan then routed each fragment
to an agent as its own paid, reviewed request, and the 422 fallback ("No separate steps found, so it was sent
as one task") never ran.

## Change

`THEN` keeps "then" and "after that" as connectors after plain whitespace ("find the failing test then fix
the bug" still splits). "afterwards", "finally" and "next" now split only after a clause break: a comma,
period or semicolon (optionally followed by "and"), or a bare "and". So "Collect the numbers. Finally, chart
them", "Find three articles, next summarize them" and "Book the flight and afterwards email me" still split.

## Trade-offs and assumptions

- "then" stays loose on purpose: "do A then B" without a comma is common in the asks the box gets. "back then"
  can still split; a narrower rule would need a model or a word list, and the splitter is meant to stay
  deterministic and offline.
- An ask written as "do A next do B" (no punctuation, no "and") is no longer split; the owner gets the
  existing "sent as one task" fallback, which costs one routed request instead of fragments.
- Lists (numbered or bulleted) and semicolon-separated asks are unchanged.

## Tests

`tests/test_plan_split_connectors.py`: mid-sentence uses are one task (`NoSteps`), and the same words after a
clause break still give two sequential steps. Four cases fail on main.
