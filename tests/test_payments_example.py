"""The reference payments agent (examples/agents/payments.py) rejects amounts that are not real, positive numbers.

`float("nan") <= 0` is False and "inf" or "1e999" parse to infinity, so a plain `amount <= 0` check let a
NaN or infinite payment reach the human's approval prompt ("Pay nan USD to ...?") and, once approved,
the ledger, where json.dumps writes NaN/Infinity that strict JSON readers reject.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import importlib.util
import json
from pathlib import Path

import pytest

from agentsmessenger.agent import Agent

PAYMENTS = Path(__file__).resolve().parent.parent / "examples" / "agents" / "payments.py"


class _OfflineAgent:
    """Stands in for Agent.connect, which would register with a running messenger."""

    def handles(self, *_capabilities):
        return lambda handler: handler


class _ApprovingTask:
    """A task whose human observer says yes to everything, and remembers what they were asked."""

    thread_id = "thr_test"

    def __init__(self):
        self.questions = []

    def confirm(self, question, **_payload):
        self.questions.append(question)
        return True


@pytest.fixture
def ledger(tmp_path):
    return tmp_path / "ledger.jsonl"


@pytest.fixture
def payments(monkeypatch, ledger):
    monkeypatch.setenv("AMSG_LEDGER", str(ledger))
    monkeypatch.setattr(Agent, "connect", classmethod(lambda _cls, *_a, **_kw: _OfflineAgent()))
    spec = importlib.util.spec_from_file_location("amsg_example_payments", PAYMENTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("amount", ["nan", "NaN", "inf", "Infinity", "1e999", float("nan"), float("inf")])
def test_non_finite_amounts_are_rejected_before_asking_the_human(payments, ledger, amount):
    task = _ApprovingTask()
    with pytest.raises(ValueError, match="finite"):
        payments.pay({"payee": "City Utilities", "amount": amount}, task)
    assert not task.questions
    assert not ledger.exists()


@pytest.mark.parametrize("amount", [0, "0", -5, "-inf"])
def test_non_positive_amounts_are_still_rejected(payments, ledger, amount):
    task = _ApprovingTask()
    with pytest.raises(ValueError):
        payments.pay({"payee": "City Utilities", "amount": amount}, task)
    assert not task.questions
    assert not ledger.exists()


def test_an_approved_payment_is_recorded_as_strict_json(payments, ledger):
    task = _ApprovingTask()
    result = payments.pay({"payee": "City Utilities", "amount": "84.12", "currency": "USD"}, task)
    assert task.questions == ["Pay 84.12 USD to City Utilities?"]
    assert result.payload["amount"] == 84.12

    def _reject(constant):
        raise ValueError(f"non-standard JSON constant {constant}")

    entry = json.loads(ledger.read_text(encoding="utf-8").strip(), parse_constant=_reject)
    assert entry["amount"] == 84.12
    assert entry["simulated"] is True
