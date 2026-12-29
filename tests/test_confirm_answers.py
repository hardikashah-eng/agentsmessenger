"""Task.confirm reads the human's answer word by word, so a refusal is never taken as a yes."""

from types import SimpleNamespace

import pytest

from agentsmessenger.agent import Task


class _HumanAnswers:
    """Stands in for the messenger client: records the question and returns one human answer."""

    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    def reply(self, envelope, intent, payload, text=None):
        self.asked.append((envelope["thread_id"], intent, payload, text))
        return {"seq": 7}

    def messages(self, thread_id, after=None):
        assert thread_id == "t1" and after == 7
        return [{"envelope": {"sender_kind": "human", "text": self.answer}}]


def _confirm(answer):
    client = _HumanAnswers(answer)
    task = Task(SimpleNamespace(client=client), {"thread_id": "t1", "payload": {"amount": 84}})
    return task.confirm("Pay 84?", timeout=5, amount=84), client


@pytest.mark.parametrize("answer", ["you'd better not", "You shouldn't", "good grief, no", "gotta say no",
                                    "okay no", "ok, but don't", "Yes, wait", "go away", "yesterday maybe",
                                    "approve? never", "Yes, but don\u2019t pay twice", "no", "", "  "])
def test_a_refusal_or_unclear_answer_does_not_confirm(answer):
    confirmed, client = _confirm(answer)
    assert confirmed is False
    assert client.asked == [("t1", "ask_human", {"amount": 84, "options": ["Yes", "No"]}, "Pay 84? (yes/no)")]


@pytest.mark.parametrize("answer", ["yes", "Y", "YES!", "yes please", "ok", "Okay.", "go ahead", "Go for it",
                                    "approve", "Approved", "yep", "yeah, pay it"])
def test_a_plain_yes_confirms(answer):
    assert _confirm(answer)[0] is True



@pytest.mark.parametrize("answer", ["sounds good", "{\"answer\": \"yes\"}", "go home"])
def test_an_answer_that_does_not_start_with_a_yes_word_does_not_confirm(answer):
    assert _confirm(answer)[0] is False
