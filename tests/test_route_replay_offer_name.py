"""Recorded offer names are untrusted input; a bad one must be a clean replay error, not a traceback."""

import json
import subprocess
import sys

import pytest

from agentsmessenger.route_replay import replay_routes


def _tied_route(first_name, second_name):
    offer = {"price_usd": 1.0, "chance": 0.8, "load": 0, "online": True}
    return [{"id": "tied", "offers": [{**offer, "agent": "a", "name": first_name},
                                      {**offer, "agent": "b", "name": second_name}]}]


@pytest.mark.parametrize("names", [(7, "x"), ({"x": 1}, {"y": 1}), (["a"], ["b"])])
def test_non_string_name_on_a_tie_is_a_value_error(names):
    with pytest.raises(ValueError, match="invalid offer name in route 'tied'"):
        replay_routes(_tied_route(*names))


def test_tie_still_breaks_on_name_and_missing_name_falls_back_to_agent():
    report = replay_routes(_tied_route("zeta", "alpha"))
    assert set(report["decisions"][0]["selections"].values()) == {"b"}
    report = replay_routes(_tied_route(None, ""))
    assert set(report["decisions"][0]["selections"].values()) == {"a"}


def test_cli_reports_bad_offer_name_without_traceback(tmp_path):
    source = tmp_path / "recorded.json"
    source.write_text(json.dumps(_tied_route(7, "x")), encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "agentsmessenger.cli", "route-replay", "--input", str(source)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 2
    assert done.stderr.startswith("route replay: invalid offer name")
    assert "Traceback" not in done.stderr
