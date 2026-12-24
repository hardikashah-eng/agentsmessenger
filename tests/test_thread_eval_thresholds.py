"""Regression thresholds must be finite: NaN compares false with everything and would switch a check off."""

import json

import pytest

from agentsmessenger.cli import main
from agentsmessenger.thread_evals import Rules, compare_threads

T0 = "2026-12-01T09:00:00+00:00"
FIELDS = ("min_finished", "min_coverage", "max_success_drop", "max_cost_rise", "max_turns_rise")


def cohort(start, cost):
    return [{"id": f"t{start + i}", "kind": "code", "agent": "coder", "outcome": "approved", "cost_usd": cost, "turns": 2,
             "human_turns": 0, "reassignments": 0, "review_rounds": 1, "created_at": T0} for i in range(25)]


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_rules_refuse_non_finite_thresholds(field, value):
    with pytest.raises(ValueError, match=field):
        Rules(**{field: value})


@pytest.mark.parametrize("field", FIELDS)
def test_rules_refuse_booleans(field):
    with pytest.raises(ValueError, match=field):
        Rules(**{field: True})


def test_a_tenfold_cost_rise_is_still_flagged_with_explicit_finite_rules():
    rules = Rules(max_cost_rise=0.2, min_finished=20)
    assert compare_threads(cohort(0, 0.1), cohort(100, 1.0), rules)["verdict"] == "worse"


@pytest.mark.parametrize("flag", ["--max-cost-rise", "--max-success-drop", "--max-turns-rise"])
@pytest.mark.parametrize("value", ["nan", "inf"])
def test_cli_names_the_bad_threshold_and_exits_2(tmp_path, capsys, flag, value):
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(cohort(0, 0.1)), encoding="utf-8")
    after.write_text(json.dumps(cohort(100, 1.0)), encoding="utf-8")
    code = main(["thread-evals", "--input", str(after), "--baseline", str(before), flag, value, "--fail-on-regression"])
    out = capsys.readouterr()
    assert code == 2
    assert not out.out
    assert flag[2:].replace("-", "_") + " must be a finite number" in out.err
