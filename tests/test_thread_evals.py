"""Thread evals score recorded work on outcome, cost and turns, and compare two sets fairly."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.cli import main
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, ThreadState
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app
from agentsmessenger.thread_evals import (
    Rules, check_rows, compare_threads, db_snapshots, outcome_of, score_threads, split_at, store_snapshots,
)

T0 = "2026-12-01T09:00:00+00:00"  # a fixed clock: no test depends on the time it runs
T1 = "2026-12-15T09:00:00Z"


def row(n, outcome="approved", cost=0.1, turns=2, kind="code", agent="coder", human=0, created=T0, **extra):
    return {"id": f"t{n}", "kind": kind, "agent": agent, "outcome": outcome, "cost_usd": cost, "turns": turns,
            "human_turns": human, "reassignments": 0, "review_rounds": 1, "created_at": created, **extra}


def batch(start, count, **kw):
    return [row(start + i, **kw) for i in range(count)]


@pytest.mark.parametrize("state,status,out", [
    ("done", "approved", "approved"), ("done", "overridden", "approved"), ("done", "skipped", "done"),
    ("done", None, "done"), ("failed", "rejected", "failed"), ("working", "pending", "open"), ("paused", None, "open"),
])
def test_outcome_from_state_and_review(state, status, out):
    assert outcome_of(state, status) == out


def test_scores_only_finished_threads_and_skips_plan_parents():
    rows = [row(1, cost=0.2, turns=2), row(2, outcome="done", cost=0.4, turns=4, agent="writer", kind="writing", human=1),
            row(3, outcome="failed", cost=0.6, turns=6), row(4, outcome="open", cost=9.0, turns=50),
            row(5, outcome="done", cost=5.0, plan=True)]
    report = score_threads(rows)
    overall = report["overall"]
    assert report["plans_skipped"] == 1
    assert (overall["threads"], overall["finished"], overall["open"]) == (4, 3, 1)
    assert overall["success_rate"] == pytest.approx(2 / 3, abs=1e-6)
    assert overall["checked_rate"] == pytest.approx(1 / 3, abs=1e-6)
    assert overall["failed_rate"] == pytest.approx(1 / 3, abs=1e-6)
    assert overall["mean_cost_usd"] == pytest.approx(0.4)          # the open thread's partial $9 is left out
    assert overall["cost_per_success_usd"] == pytest.approx(0.6)   # $1.20 spent for two successes
    assert overall["mean_turns"] == 4 and overall["median_turns"] == 4
    assert overall["human_touch_rate"] == pytest.approx(1 / 3, abs=1e-6)
    assert report["by_agent"]["coder"]["finished"] == 2 and report["by_agent"]["writer"]["success_rate"] == 1
    assert list(report["by_kind"]) == ["code", "writing"]
    assert score_threads(rows) == report  # same input, same report


def test_nothing_finished_gives_no_rates_rather_than_zero():
    overall = score_threads([row(1, outcome="open")])["overall"]
    assert overall["finished"] == 0
    assert overall["success_rate"] is None and overall["mean_cost_usd"] is None and overall["cost_per_success_usd"] is None


@pytest.mark.parametrize("bad,match", [
    ([row(1), row(1)], "unique"), ([row(1, outcome="won")], "outcome"), ([row(1, cost=-1)], "cost_usd"),
    ([row(1, cost=float("nan"))], "cost_usd"), ([row(1, cost=True)], "cost_usd"), ([row(1, turns=True)], "turns"),
    ([row(1, turns=1.5)], "turns"), ([row(1, created="yesterday")], "Invalid|isoformat"), ({"id": "x"}, "array"),
])
def test_bad_snapshots_fail_closed(bad, match):
    with pytest.raises(ValueError, match=match):
        check_rows(bad)


def test_too_few_threads_is_not_enough_data_even_when_worse():
    report = compare_threads(batch(0, 5), batch(10, 5, outcome="failed"))
    assert report["verdict"] == "not_enough_data" and not report["regressions"]
    assert report["changes"]["success_rate"] == -1


def test_success_drop_past_threshold_is_worse():
    before = batch(0, 20)
    after = batch(100, 18) + batch(200, 2, outcome="failed")
    report = compare_threads(before, after)
    assert report["verdict"] == "worse" and report["regressions"] == ["success_rate"]
    assert report["changes"]["success_rate"] == pytest.approx(-0.1)
    assert report["coverage"] == 1
    # A looser rule lets the same change through.
    assert compare_threads(before, after, Rules(max_success_drop=0.1))["verdict"] == "same"


def test_cost_and_turns_rises_and_falls():
    before = batch(0, 20, cost=0.10, turns=4)
    assert compare_threads(before, batch(100, 20, cost=0.13, turns=4))["regressions"] == ["mean_cost_usd"]
    assert compare_threads(before, batch(100, 20, cost=0.10, turns=5))["regressions"] == ["mean_turns"]
    better = compare_threads(before, batch(100, 20, cost=0.05, turns=2))
    assert better["verdict"] == "better" and better["changes"]["mean_cost_usd"] == pytest.approx(-0.5)
    assert compare_threads(before, batch(100, 20, cost=0.11, turns=4))["verdict"] == "same"


def test_rise_from_a_zero_cost_baseline_is_not_read_as_a_regression():
    report = compare_threads(batch(0, 20, cost=0), batch(100, 20, cost=0.5))
    assert report["changes"]["mean_cost_usd"] is None and report["verdict"] == "same"


def test_mix_adjustment_does_not_blame_routing_for_harder_work():
    # Same agents, same per-type results; the later set just holds more of the hard type of work.
    before = batch(0, 30, kind="writing") + batch(100, 7, kind="code") + batch(200, 3, kind="code", outcome="failed")
    after = batch(300, 10, kind="writing") + batch(400, 21, kind="code") + batch(500, 9, kind="code", outcome="failed")
    report = compare_threads(before, after)
    assert report["after"]["success_rate"] < report["before"]["success_rate"] - 0.05  # raw numbers would cry regression
    assert report["changes"]["success_rate"] == pytest.approx(0)
    assert report["verdict"] == "same"


def test_no_shared_type_of_work_is_not_comparable():
    report = compare_threads(batch(0, 20, kind="writing"), batch(100, 20, kind="code"))
    assert report["verdict"] == "not_comparable" and report["coverage"] == 0


def test_split_by_start_time():
    rows = batch(0, 3, created=T0) + batch(10, 2, created=T1)
    before, after = split_at(rows, "2026-12-10T00:00:00Z")
    assert [r["id"] for r in before] == ["t0", "t1", "t2"] and [r["id"] for r in after] == ["t10", "t11"]
    naive = split_at(rows, "2026-12-15T09:00:00")  # a time with no zone is read as UTC
    assert len(naive[1]) == 2
    with pytest.raises(ValueError, match="created_at"):
        split_at([{k: v for k, v in row(1).items() if k != "created_at"}], T1)


def test_rules_reject_nonsense():
    with pytest.raises(ValueError):
        Rules(min_finished=0)
    with pytest.raises(ValueError):
        Rules(max_cost_rise=-0.1)


def _recorded(path):
    """Three threads on a real store: one done after two agent turns, one failed, one still open."""
    bus = Bus(Store(str(path)), router=RouterConfig(verify=False), seed=1)
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=0.01))
    done = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="code.task"), subject="fix the bug"))
    bus.claim(coder, done.thread_id)
    bus.send(coder, EnvelopeIn(intent="inform", thread_id=done.thread_id, text="on it", cost_usd=0.01))
    bus.send(coder, EnvelopeIn(intent="result", thread_id=done.thread_id, text="fixed", cost_usd=0.02))
    bus.set_state(coder, done.thread_id, ThreadState.done)
    failed = bus.send(None, EnvelopeIn(intent="request", to=Address(agent="coder"), subject="impossible"))
    bus.claim(coder, failed.thread_id)
    bus.set_state(None, failed.thread_id, ThreadState.failed)
    bus.send(None, EnvelopeIn(intent="request", to=Address(agent="coder"), subject="later"))
    return bus, done.thread_id


def test_snapshots_from_a_store_count_turns_after_the_ask(tmp_path):
    bus, done_id = _recorded(tmp_path / "live.db")
    rows = {r["id"]: r for r in store_snapshots(bus.store)}
    assert len(rows) == 3
    done = rows[done_id]
    assert done["outcome"] == "done" and done["agent"] == "coder" and done["kind"]
    assert done["turns"] == 2 and done["human_turns"] == 0  # the owner's ask is not a turn; system notes aren't either
    assert done["cost_usd"] == pytest.approx(0.03)
    assert sorted(r["outcome"] for r in rows.values()) == ["done", "failed", "open"]
    with pytest.raises(ValueError, match="limit"):
        store_snapshots(bus.store, 0)


def test_database_read_leaves_the_file_untouched(tmp_path):
    path = tmp_path / "live.db"
    # Hold the bus like a running server would. Dropped, its connection would close whenever the
    # garbage collector reached it, and closing checkpoints and deletes live.db-wal mid-test.
    bus, _ = _recorded(path)
    files = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    rows = db_snapshots(str(path))
    assert len(rows) == 3
    after = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    # Every file that was there is byte-for-byte the same. A read-only open of a WAL database
    # may leave SQLite's empty -wal and shared-memory index beside it; nothing is written to the WAL.
    assert {name: after[name] for name in files} == files
    assert set(after) - set(files) <= {"live.db-wal", "live.db-shm"}
    assert not after.get("live.db-wal", b"") or after.get("live.db-wal") == files.get("live.db-wal")
    with pytest.raises(ValueError, match="no database"):
        db_snapshots(str(tmp_path / "missing.db"))
    assert bus.store is not None  # still open: the read happened beside a live connection


def test_cli_dump_then_compare_and_gate(tmp_path, capsys):
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(batch(0, 20)), encoding="utf-8")
    after.write_text(json.dumps(batch(100, 15) + batch(200, 5, outcome="failed")), encoding="utf-8")
    assert main(["thread-evals", "--input", str(after), "--baseline", str(before)]) == 0  # report only, by default
    report = json.loads(capsys.readouterr().out)
    assert report["comparison"]["verdict"] == "worse" and report["overall"]["finished"] == 20
    assert main(["thread-evals", "--input", str(after), "--baseline", str(before), "--fail-on-regression"]) == 1
    capsys.readouterr()
    assert main(["thread-evals", "--input", str(after), "--baseline", str(before), "--fail-on-regression",
                 "--max-success-drop", "0.3"]) == 0
    capsys.readouterr()
    assert main(["thread-evals", "--input", str(after), "--split-at", T1, "--min-threads", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["comparison"]["verdict"] == "not_enough_data"  # nothing after T1


def test_cli_dumps_a_database_and_reports_bad_input(tmp_path, capsys):
    db = tmp_path / "live.db"
    _recorded(db)
    assert main(["thread-evals", "--db", str(db), "--dump"]) == 0
    dumped = json.loads(capsys.readouterr().out)
    assert len(check_rows(dumped)) == 3
    bad = tmp_path / "bad.json"
    bad.write_text("[{\"id\": 1}]", encoding="utf-8")
    assert main(["thread-evals", "--input", str(bad)]) == 2
    assert "unique string id" in capsys.readouterr().err
    assert main(["thread-evals", "--input", str(Path(tmp_path) / "nope.json")]) == 2


def test_observer_api_scores_and_splits():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    http = TestClient(create_app(bus, observer_token="obs_test", tick_seconds=0))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    env = bus.send(None, EnvelopeIn(intent="request", to=Address(agent="coder"), subject="fix"))
    bus.claim(coder, env.thread_id)
    bus.send(coder, EnvelopeIn(intent="result", thread_id=env.thread_id, text="done", cost_usd=0.05))
    bus.set_state(coder, env.thread_id, ThreadState.done)
    assert http.get("/v1/observe/thread-evals").status_code == 401
    h = {"Authorization": "Bearer obs_test"}
    report = http.get("/v1/observe/thread-evals", headers=h).json()
    assert report["overall"]["finished"] == 1 and report["by_agent"]["coder"]["mean_cost_usd"] == pytest.approx(0.05)
    split = http.get("/v1/observe/thread-evals", params={"split_at": "2000-01-01T00:00:00Z"}, headers=h).json()
    assert split["comparison"]["verdict"] == "not_enough_data" and split["comparison"]["after"]["finished"] == 1
    assert http.get("/v1/observe/thread-evals", params={"split_at": "soon"}, headers=h).status_code == 422
