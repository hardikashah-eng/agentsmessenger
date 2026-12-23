"""Recorded online/exact flags must be real booleans: the string "false" is truthy in Python."""

import json
import subprocess
import sys

import pytest

from agentsmessenger.route_replay import replay_routes


def _offer(agent, price, **extra):
    return {"agent": agent, "price_usd": price, "chance": 0.9, "online": True, **extra}


def _route(offers, **extra):
    return [{"id": "r1", "offers": offers, **extra}]


@pytest.mark.parametrize("flag", ["false", "true", 0, 1, None, [], {}])
def test_non_boolean_online_flag_is_rejected(flag):
    rows = _route([_offer("offline", 1.0, online=flag), _offer("live", 1.1)])
    with pytest.raises(ValueError, match="online/exact"):
        replay_routes(rows)


@pytest.mark.parametrize("flag", ["false", "yes", 1, None])
def test_non_boolean_exact_in_replay_metadata_is_rejected(flag):
    memo = {"effective_cost": 1.0, "pass_chance": 0.9, "eta_ratio": 1.0}
    rows = _route([_offer("a", 1.0, replay={**memo, "exact": flag}), _offer("b", 1.0, replay={**memo, "exact": False})])
    with pytest.raises(ValueError, match="online/exact"):
        replay_routes(rows)


def test_non_boolean_route_level_exact_is_rejected():
    with pytest.raises(ValueError, match="online/exact"):
        replay_routes(_route([_offer("a", 1.0), _offer("b", 1.0)], exact="false"))


def test_recorded_offline_worker_is_not_preferred():
    # Same features except online: the live worker wins under every policy, and a missing flag means offline.
    for offline in (_offer("offline", 1.0, online=False), {"agent": "offline", "price_usd": 1.0, "chance": 0.9}):
        report = replay_routes(_route([offline, _offer("live", 1.1)]))
        assert set(report["decisions"][0]["selections"].values()) == {"live"}


def test_boolean_exact_flag_still_ranks():
    memo = {"effective_cost": 1.0, "pass_chance": 0.9, "eta_ratio": 1.0}
    rows = _route([_offer("loose", 1.0, replay={**memo, "exact": False}),
                   _offer("match", 1.0, replay={**memo, "effective_cost": 1.02, "exact": True})])
    assert set(replay_routes(rows)["decisions"][0]["selections"].values()) == {"match"}


def test_cli_reports_bad_flag_and_exits_2(tmp_path):
    source = tmp_path / "recorded.json"
    source.write_text(json.dumps(_route([_offer("offline", 1.0, online="false"), _offer("live", 1.1)])), encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "agentsmessenger.cli", "route-replay", "--input", str(source)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 2
    assert done.stderr.startswith("route replay: ") and "online/exact" in done.stderr
