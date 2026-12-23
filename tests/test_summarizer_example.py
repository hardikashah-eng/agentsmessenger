"""The reference summarizer agent (examples/agents/summarizer.py) only accepts a positive whole max_words.

`text.split()[:max_words]` with a negative max_words slices words off the end instead, so
{"max_words": -1} came back as the whole text minus its last word, labelled a summary; 0 came back
empty, and the LLM path was asked to "Summarize in at most -1 words".
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import importlib.util
from pathlib import Path

import pytest

from agentsmessenger.agent import Agent

SUMMARIZER = Path(__file__).resolve().parent.parent / "examples" / "agents" / "summarizer.py"
TEXT = "Alpha one two. Beta three four five. Gamma six seven eight nine. Delta ten."


class _OfflineAgent:
    """Stands in for Agent.connect, which would register with a running messenger."""

    def handles(self, *_capabilities):
        return lambda handler: handler


class _Task:
    text = ""

    def __init__(self):
        self.updates = []

    def progress(self, text, **_payload):
        self.updates.append(text)


@pytest.fixture
def summarizer(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(Agent, "connect", classmethod(lambda _cls, *_a, **_kw: _OfflineAgent()))
    spec = importlib.util.spec_from_file_location("amsg_example_summarizer", SUMMARIZER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("max_words", [-1, -3, 0, "0", "-5"])
def test_max_words_below_one_is_rejected(summarizer, max_words):
    task = _Task()
    with pytest.raises(ValueError, match="max_words"):
        summarizer.summarize({"text": TEXT, "max_words": max_words}, task)
    assert not task.updates


@pytest.mark.parametrize("max_words", [2.9, "2.9", "abc", "", True, False, [5], "\u00b2"])
def test_max_words_that_is_not_a_whole_number_is_rejected(summarizer, max_words):
    with pytest.raises(ValueError, match="max_words"):
        summarizer.summarize({"text": TEXT, "max_words": max_words}, _Task())


@pytest.mark.parametrize("max_words, expected", [
    (5, "Alpha one two."),
    ("5", "Alpha one two."),
    (5.0, "Alpha one two."),
    (" 9 ", "Alpha one two. Beta three four five."),
])
def test_whole_numbers_still_summarize(summarizer, max_words, expected):
    result = summarizer.summarize({"text": TEXT, "max_words": max_words}, _Task())
    assert result.text == expected


@pytest.mark.parametrize("payload", [{"text": TEXT}, {"text": TEXT, "max_words": None}])
def test_missing_or_null_max_words_uses_the_default(summarizer, payload):
    assert summarizer.summarize(payload, _Task()).text == TEXT


def test_a_huge_max_words_returns_the_whole_text(summarizer):
    assert summarizer.summarize({"text": TEXT, "max_words": 10**9}, _Task()).text == TEXT


def test_the_llm_path_is_not_asked_for_a_negative_word_count(summarizer, monkeypatch):
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setattr(summarizer, "llm_summary", lambda _text, max_words: calls.append(max_words) or ("ok", 0.0))
    with pytest.raises(ValueError, match="at least 1"):
        summarizer.summarize({"text": TEXT, "max_words": -1}, _Task())
    assert not calls
    assert summarizer.summarize({"text": TEXT, "max_words": 7}, _Task()).text == "ok"
    assert calls == [7]
