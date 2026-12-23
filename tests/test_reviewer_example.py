"""The reference reviewer's offline checks (examples/agents/reviewer.py) on markdown results.

Coding agents answer in markdown: prose around ```python fences. Only the fenced code should be compiled,
and fences nested anywhere in the payload should be found.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import importlib.util
from pathlib import Path

import pytest

from agentsmessenger.agent import Agent

REVIEWER = Path(__file__).resolve().parent.parent / "examples" / "agents" / "reviewer.py"

GOOD = "I added the helper:\n\n```python\ndef add(a, b):\n    return a + b\n```\n\nAll tests pass."
BROKEN = "Done:\n\n```python\ndef add(a, b)\n    return a + b\n```\n"


class _OfflineAgent:
    """Stands in for Agent.connect, which would register with a running messenger."""

    def reviews(self, *_capabilities):
        return lambda handler: handler


@pytest.fixture
def reviewer(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(Agent, "connect", classmethod(lambda _cls, *_a, **_kw: _OfflineAgent()))
    spec = importlib.util.spec_from_file_location("amsg_example_reviewer", REVIEWER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_valid_code_in_markdown_is_approved(reviewer):
    verdict = reviewer.offline_review({"payload": {"output": GOOD}}, "code")
    assert verdict.approve, verdict.notes


def test_broken_fenced_code_nested_in_the_payload_is_rejected(reviewer):
    verdict = reviewer.offline_review({"payload": {"result": {"files": [BROKEN]}}}, "code")
    assert not verdict.approve
    assert "does not compile" in verdict.notes


def test_broken_fenced_code_at_the_top_level_is_rejected(reviewer):
    verdict = reviewer.offline_review({"payload": {"output": BROKEN}}, "code")
    assert not verdict.approve


def test_other_languages_and_prose_are_not_compiled(reviewer):
    text = ("from the logs, the fix works.\n\n```bash\nimport-data --all\n```\n\n"
            "```\nclass Foo: pass\n```\n\n```js\nimport x from 'y'\n```\n")
    verdict = reviewer.offline_review({"payload": {"output": text}}, "code")
    assert verdict.approve, verdict.notes


def test_plain_python_string_is_still_compiled(reviewer):
    assert reviewer.offline_review({"payload": {"code": "def f():\n    return 1\n"}}, "code").approve
    assert not reviewer.offline_review({"payload": {"code": "def f(:\n    return 1\n"}}, "code").approve


def test_indented_fence_in_a_list_item_is_dedented(reviewer):
    text = "1. Add this:\n\n   ```python\n   def f():\n       return 1\n   ```\n"
    assert reviewer.offline_review({"payload": {"output": text}}, "code").approve
