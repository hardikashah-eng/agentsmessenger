"""examples/agents/run_all.py: one dead agent must not leave the process running as if all were serving."""

import importlib.util
import io
import re
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

RUN_ALL = Path(__file__).resolve().parents[1] / "examples" / "agents" / "run_all.py"

# Runs run_all.py as __main__ with fake agent modules already in sys.modules, so no server is needed.
CHILD = r'''
import runpy, signal, sys, threading, time, types

signal.signal(signal.SIGINT, signal.default_int_handler)  # a child of a backgrounded shell would otherwise ignore Ctrl-C
FAIL = set(sys.argv[2].split(",")) if sys.argv[2] else set()


def say(line):
    sys.stdout.write(line + "\n")  # one write per line, so lines from different threads don't interleave
    sys.stdout.flush()


class Fake:
    def __init__(self, name):
        self.name, self._stop = name, threading.Event()

    def run(self):
        say("serving " + self.name)
        if self.name in FAIL:
            time.sleep(0.2)
            raise ConnectionError("event stream broke: server restarted")
        self._stop.wait()

    def stop(self):
        say("stopped " + self.name)
        self._stop.set()


for n in ["summarizer", "researcher", "coder", "payments", "reviewer"]:
    sys.modules[n] = types.SimpleNamespace(agent=Fake(n))
runpy.run_path(sys.argv[1], run_name="__main__")
'''


def _child(tmp_path: Path, fail: str) -> list[str]:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    return [sys.executable, str(script), str(RUN_ALL), fail]


def _load_run_all() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("run_all_under_test", RUN_ALL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeAgent:
    def __init__(self, returns_at_once: bool = False) -> None:
        self.returns_at_once = returns_at_once
        self.stopped = threading.Event()

    def run(self) -> None:
        if not self.returns_at_once:
            self.stopped.wait(10)

    def stop(self) -> None:
        self.stopped.set()


def test_a_dead_agent_ends_the_process_with_status_1(tmp_path):
    try:
        proc = subprocess.run(_child(tmp_path, "coder"), capture_output=True, text=True, timeout=20, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail("run_all kept running with a dead agent and never reported it")
    assert proc.returncode == 1
    assert "coder stopped unexpectedly" in proc.stderr
    assert "ConnectionError" in proc.stderr  # the agent's own traceback is still shown
    for n in ["summarizer", "researcher", "payments", "reviewer"]:
        assert f"stopped {n}" in proc.stdout


def test_agents_that_all_fail_at_start_do_not_exit_0(tmp_path):
    every = "summarizer,researcher,coder,payments,reviewer"
    proc = subprocess.run(_child(tmp_path, every), capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 1


@pytest.mark.skipif(sys.platform == "win32", reason="sends SIGINT to a child process")
def test_ctrl_c_stops_every_agent_and_exits_0(tmp_path):
    with subprocess.Popen(_child(tmp_path, ""), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        assert proc.stdout is not None
        seen = set()
        while len(seen) < 5:
            line = proc.stdout.readline()
            assert line, "child exited before all agents started"
            seen.update(re.findall(r"serving (\w+)", line))
        time.sleep(0.3)  # let run_all reach its wait loop
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    for n in ["summarizer", "researcher", "coder", "payments", "reviewer"]:
        assert f"stopped {n}" in out


def test_supervise_stops_the_others_when_one_returns():
    run_all = _load_run_all()
    healthy, dead = FakeAgent(), FakeAgent(returns_at_once=True)
    out = io.StringIO()
    started = time.monotonic()
    assert run_all.supervise({"summarizer": healthy, "coder": dead}, poll_s=0.01, out=out) == 1
    assert time.monotonic() - started < 5
    assert healthy.stopped.is_set()
    assert "coder stopped unexpectedly" in out.getvalue()


def test_supervise_returns_0_on_ctrl_c(monkeypatch):
    run_all = _load_run_all()

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_all, "time", types.SimpleNamespace(sleep=interrupt))
    agents = {"summarizer": FakeAgent(), "coder": FakeAgent()}
    assert run_all.supervise(agents, out=io.StringIO()) == 0
    assert all(a.stopped.is_set() for a in agents.values())
