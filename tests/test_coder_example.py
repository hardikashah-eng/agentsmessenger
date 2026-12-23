"""The coder example checks the payload's timeout before asking anyone, and shows it in the approval prompt."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from agentsmessenger.agent import Agent

CODER = Path(__file__).resolve().parent.parent / "examples" / "agents" / "coder.py"


class FakeAgent:
    def __init__(self):
        self.handlers = {}

    def handles(self, capability=None):
        def deco(fn):
            self.handlers[capability] = fn
            return fn
        return deco


class FakeTask:
    def __init__(self, answer=True):
        self.answer = answer
        self.asked = []
        self.notes = []

    def confirm(self, question, **payload):
        self.asked.append((question, payload))
        return self.answer

    def progress(self, text, **_payload):
        self.notes.append(text)


@pytest.fixture(name="env")
def env_fixture(monkeypatch, tmp_path):
    """Load examples/agents/coder.py without a messenger, with a fake `claude` first on PATH."""
    fake = FakeAgent()

    def _connect(*_args, **_kwargs):
        return fake

    monkeypatch.setattr(Agent, "connect", _connect)
    root = tmp_path / "workspaces"
    monkeypatch.setenv("AMSG_CODER_ROOT", str(root))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text('#!/bin/sh\n'
                      'echo "$@" >> "$FAKE_CLAUDE_LOG"\n'
                      'if [ -n "$FAKE_CLAUDE_SLEEP" ]; then exec sleep "$FAKE_CLAUDE_SLEEP"; fi\n'
                      'echo done\n', encoding="utf-8")
    claude.chmod(0o755)
    log = tmp_path / "claude.log"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    spec = importlib.util.spec_from_file_location("coder_example_under_test", CODER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {"module": module, "handler": fake.handlers["code.task"], "workspace": root / "repo", "log": log}


@pytest.mark.parametrize("timeout", [-5, 0, "abc", 10**9, 3601, float("nan"), float("inf"), "inf", True, [60]])
def test_a_bad_timeout_is_refused_before_the_human_is_asked(env, timeout):
    task = FakeTask()
    with pytest.raises(ValueError, match="timeout"):
        env["handler"]({"prompt": "fix the login bug", "workspace": "repo", "timeout": timeout}, task)
    assert not task.asked
    assert not env["workspace"].exists()
    assert not env["log"].exists()


def test_the_approval_prompt_shows_the_default_timeout(env):
    task = FakeTask()
    out = env["handler"]({"prompt": "fix the login bug", "workspace": "repo"}, task)
    assert len(task.asked) == 1
    question, payload = task.asked[0]
    assert "for up to 15 min" in question
    assert payload["timeout_s"] == 900
    assert out.payload["output"] == "done"
    assert env["log"].read_text(encoding="utf-8").strip() == "-p fix the login bug"


@pytest.mark.parametrize("timeout, shown, seconds", [(120, "2 min", 120), ("600", "10 min", 600), (90, "90 s", 90),
                                                     (3600, "60 min", 3600), (2.5, "2.5 s", 2.5)])
def test_the_approval_prompt_shows_the_timeout_asked_for(env, timeout, shown, seconds):
    task = FakeTask()
    env["handler"]({"prompt": "add tests", "workspace": "repo", "timeout": timeout}, task)
    assert len(task.asked) == 1
    question, payload = task.asked[0]
    assert f"for up to {shown} with" in question
    assert payload["timeout_s"] == seconds


def test_a_declined_run_creates_nothing(env):
    task = FakeTask(answer=False)
    with pytest.raises(env["module"].HumanDeclined):
        env["handler"]({"prompt": "add tests", "workspace": "repo", "timeout": 60}, task)
    assert not env["workspace"].exists()
    assert not env["log"].exists()


def test_the_checked_timeout_is_the_one_enforced(env, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "30")
    with pytest.raises(subprocess.TimeoutExpired) as info:
        env["handler"]({"prompt": "slow", "workspace": "repo", "timeout": 1}, FakeTask())
    assert info.value.timeout == 1
