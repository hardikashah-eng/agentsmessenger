"""Wrong owner passwords are limited per address and overall, so made-up addresses can't buy unlimited guesses."""
# pylint: disable=redefined-outer-name

import time
import types

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import owner as owner_module
from agentsmessenger.bus import Bus
from agentsmessenger.owner import FAIL_WINDOW_S, MAX_FAILS_OVERALL, MAX_FAILS_PER_ADDRESS, Owner
from agentsmessenger.server import create_app
from agentsmessenger.store import Store

PW = "correct horse battery"


@pytest.fixture
def clock(monkeypatch):
    """A monotonic clock the test moves by hand."""
    now = [1000.0]
    monkeypatch.setattr(owner_module, "time", types.SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    return now


def guess_from(owner, who):
    """One wrong password from `who`, as the login form handles it. False when it was refused unchecked."""
    if owner.throttled(who):
        return False
    assert not owner.check_password("wrong password")
    owner.failed(who)
    return True


def test_one_address_is_still_limited(clock):
    owner = Owner(Store())
    owner.set_password(PW)
    assert all(guess_from(owner, "203.0.113.7") for _ in range(MAX_FAILS_PER_ADDRESS))
    assert owner.throttled("203.0.113.7")
    assert not owner.throttled("198.51.100.1")  # someone else may still try
    clock[0] += FAIL_WINDOW_S + 1
    assert not owner.throttled("203.0.113.7")


def test_new_address_per_guess_hits_the_overall_limit(clock):
    owner = Owner(Store())
    owner.set_password(PW)
    accepted = 0
    for i in range(10 * MAX_FAILS_OVERALL):
        if not guess_from(owner, f"10.0.{i // 256}.{i % 256}"):
            break
        accepted += 1
    assert accepted == MAX_FAILS_OVERALL
    assert owner.throttled("192.0.2.200")
    clock[0] += FAIL_WINDOW_S + 1
    assert not owner.throttled("192.0.2.200")
    assert not owner._fails  # pylint: disable=protected-access  # old made-up addresses are forgotten, not kept forever


def test_login_with_a_new_forwarded_address_each_time_is_throttled():
    http = TestClient(create_app(Bus(Store()), tick_seconds=0))
    assert http.post("/v1/session/setup", json={"password": PW}).status_code == 200
    stranger = TestClient(http.app)
    codes = [stranger.post("/v1/session/login", json={"password": "wrong"},
                           headers={"X-Forwarded-For": f"10.1.{i // 256}.{i % 256}"}).status_code
             for i in range(MAX_FAILS_OVERALL + 1)]
    assert codes[:MAX_FAILS_OVERALL] == [401] * MAX_FAILS_OVERALL and codes[-1] == 429
    assert stranger.post("/v1/session/login", json={"password": PW}, headers={"X-Forwarded-For": "10.9.9.9"}).status_code == 429
