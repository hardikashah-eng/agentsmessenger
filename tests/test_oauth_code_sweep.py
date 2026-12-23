"""Abandoned OAuth authorization codes are swept when the next code is issued, not only when one is taken."""

from datetime import timedelta

from agentsmessenger import Store
from agentsmessenger.models import utcnow


def _code_rows(store):
    return store._db.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0]  # pylint: disable=protected-access  # row count only


def _data(n):
    return {"client_id": "amc_test", "agent_id": f"agt_{n}", "redirect_uri": "https://app.example/cb",
            "challenge": "c", "scope": "agent", "resource": ""}


def test_issuing_a_code_sweeps_abandoned_expired_codes(monkeypatch):
    store = Store()
    start = utcnow()
    for n in range(3):  # three consents the app never exchanged
        store.oauth_save_code(f"amac_old{n}", _data(n), start + timedelta(minutes=10))
    assert _code_rows(store) == 3

    later = start + timedelta(hours=1)  # every abandoned code has expired by now
    monkeypatch.setattr("agentsmessenger.store.utcnow", lambda: later)
    store.oauth_save_code("amac_new", _data(9), later + timedelta(minutes=10))

    assert _code_rows(store) == 1
    assert store.oauth_take_code("amac_new") == _data(9)
    assert _code_rows(store) == 0


def test_live_codes_survive_the_sweep_and_expired_ones_stay_unusable():
    store = Store()
    soon = utcnow() + timedelta(minutes=10)
    store.oauth_save_code("amac_live", _data(1), soon)
    store.oauth_save_code("amac_dead", _data(2), utcnow() - timedelta(seconds=1))
    store.oauth_save_code("amac_other", _data(3), soon)

    assert _code_rows(store) == 2  # the expired code went; both live ones stayed
    assert store.oauth_take_code("amac_dead") is None
    assert store.oauth_take_code("amac_live") == _data(1)
    assert store.oauth_take_code("amac_live") is None  # still single use
    assert store.oauth_take_code("amac_other") == _data(3)
