"""Task breakdown: "next", "finally" and "afterwards" split an ask only where they start a new clause."""

import pytest

from agentsmessenger.planner import NoSteps, PlanIn, plan_steps, split_task


@pytest.mark.parametrize("text", [
    "Write a summary of the next quarter plan",
    "Our team finally shipped the feature, write release notes for it",
    "Explain what happened afterwards in the story",
    "Draft the agenda for next week's offsite",
])
def test_mid_sentence_connector_words_are_one_task(text):
    assert split_task(text) == ("", [], False)
    with pytest.raises(NoSteps):
        plan_steps(PlanIn(text=text))


@pytest.mark.parametrize("text, steps", [
    ("Find three articles on A2A, next summarize them", ["Find three articles on A2A", "Summarize them"]),
    ("Collect the numbers. Finally, chart them", ["Collect the numbers", "Chart them"]),
    ("Book the flight and afterwards email me the times", ["Book the flight", "Email me the times"]),
    ("Find the failing test; next fix the bug", ["Find the failing test", "Fix the bug"]),
])
def test_connector_words_after_a_clause_break_still_split(text, steps):
    assert split_task(text) == ("", steps, True)
    _, planned = plan_steps(PlanIn(text=text))
    assert [s["text"] for s in planned] == steps
    assert [s["depends_on"] for s in planned] == [[], [1]]


def test_then_still_splits_without_punctuation():
    assert split_task("Find the failing test then fix the bug") == ("", ["Find the failing test", "Fix the bug"], True)
