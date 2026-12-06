"""Offline replay must compare the same cohort, without inventing outcomes."""

import json
from pathlib import Path
from subprocess import check_output
import sys

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn
from agentsmessenger.route_replay import load_routes, replay_routes


def _offers():
    return [
        {"agent": "cheap", "price_usd": 1, "chance": 0.4, "online": True},
        {"agent": "quality", "price_usd": 2, "chance": 0.9, "online": True},
    ]


def test_cli_compares_outcomes_on_same_rows_and_does_not_invent_missing(tmp_path):
    rows = [
        {"id": "matched", "offers": _offers(), "outcomes": {
            "cheap": {"approved": False, "cost_usd": 0.8, "pickup_s": 8},
            "quality": {"approved": True, "cost_usd": 1.7, "pickup_s": 5},
        }},
        {"id": "observed-cheap-only", "offers": _offers(), "outcomes": {
            "cheap": {"approved": True, "cost_usd": 0},
        }},
    ]
    source = tmp_path / "recorded.json"
    source.write_text(json.dumps(rows), encoding="utf-8")
    report = json.loads(check_output([sys.executable, "-m", "agentsmessenger.cli", "route-replay", "--input", str(source)]))
    assert report["different_choices"] == 2
    assert report["policies"]["cheapest"]["approval_samples"] == 2
    assert report["policies"]["quality"]["approval_samples"] == 1
    assert report["paired_policies"]["cheapest"] == {
        "approval_samples": 1, "approved_result_rate": 0,
        "cost_samples": 1, "mean_cost_usd": 0.8, "pickup_samples": 1, "mean_pickup_seconds": 8,
    }
    assert report["paired_policies"]["quality"]["approved_result_rate"] == 1
    assert report["paired_policies"]["quality"]["mean_pickup_seconds"] == 5
    assert json.loads(source.read_text(encoding="utf-8")) == rows


def test_native_sqlite_reader_does_not_mutate_a_messenger_record(tmp_path):
    path = tmp_path / "repo.db"
    bus = Bus(Store(str(path)), seed=2)
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["research"], cost_hint_usd=1))
    env = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="research")))
    bus.claim(worker, env.thread_id)
    before = path.read_bytes()
    wal = Path(str(path) + "-wal")
    before_wal = wal.read_bytes()
    rows = load_routes(str(path))
    assert rows[0]["outcomes"][worker.id]["approved"] is None  # no review, not a rejection
    assert rows[0]["outcomes"][worker.id]["pickup_s"] >= 0
    report = replay_routes(rows)
    assert not report["decisions"][0]["approximate_features"]
    assert report["paired_policies"]["cheapest"]["approved_result_rate"] is None
    assert path.read_bytes() == before
    assert wal.read_bytes() == before_wal


def test_invalid_or_duplicate_routes_fail_closed(tmp_path):
    with pytest.raises(ValueError, match="unique"):
        replay_routes([{"id": "r", "offers": _offers()}] * 2)
    with pytest.raises(ValueError, match="ranking"):
        replay_routes([{"id": "r", "offers": [dict(_offers()[0], chance=0)]}])
    with pytest.raises(ValueError, match="limit"):
        load_routes(str(tmp_path / "does-not-exist"), 0)


def test_balanced_baseline_uses_pairwise_common_support():
    offers = [
        {"agent": "cheap", "price_usd": 1, "chance": 0.25, "online": True},
        {"agent": "balanced", "price_usd": 2, "chance": 0.65, "online": True},
        {"agent": "quality", "price_usd": 4, "chance": 0.95, "online": True},
    ]
    report = replay_routes([{"id": "paired", "offers": offers, "outcomes": {
        "balanced": {"approved": True}, "cheap": {"approved": False}
    }}])
    assert report["baseline"] == "balanced"
    assert report["decisions"][0]["selections"] == {
        "balanced": "balanced", "cheapest": "cheap", "quality": "quality"
    }
    assert report["baseline_comparisons"]["cheapest"]["balanced"]["approval_samples"] == 1
    assert report["baseline_comparisons"]["cheapest"]["balanced"]["approved_result_rate"] == 1
    assert report["baseline_comparisons"]["quality"]["balanced"]["approval_samples"] == 0
    assert report["paired_policies"]["balanced"]["approval_samples"] == 0
