"""A request whose deadline has no timezone still takes bids with an ETA (it is read as UTC)."""

from datetime import datetime, timedelta, timezone

import pytest

from agentsmessenger import Bus, EnvelopeIn, Intent, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, Thread, utcnow


def _market():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0, auction_window_s=60))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    other, _ = bus.register(AgentCard(name="other", capabilities=["code.task"]))
    return bus, user, coder, other


def _auction(bus, user, deadline):
    env = EnvelopeIn(intent=Intent.request, to={"capability": "code.task"}, payload={"x": 1},
                     bidding="auction", deadline=deadline)
    return bus.send(user, env).thread_id


def test_naive_deadline_is_stored_as_utc():
    bus, user, _, _ = _market()
    naive = (utcnow() + timedelta(hours=1)).replace(tzinfo=None, microsecond=0)
    t = bus.get_thread(_auction(bus, user, naive))
    assert t.deadline == naive.replace(tzinfo=timezone.utc)
    assert t.deadline.tzinfo is not None


def test_bid_with_eta_on_naive_deadline_is_judged_not_crashed():
    bus, user, coder, other = _market()
    tid = _auction(bus, user, (utcnow() + timedelta(hours=1)).replace(tzinfo=None))
    got = bus.submit_bid(coder, tid, 0.01, eta_s=600)
    assert got["accepted"] is True
    with pytest.raises(GuardError) as e:
        bus.submit_bid(other, tid, 0.01, eta_s=7200)
    assert e.value.code == "too_slow"


def test_stored_naive_deadline_is_read_back_as_utc():
    now = utcnow()
    raw = Thread(id="thr_x", subject="s", state="open", creator="a", created_at=now, updated_at=now).model_dump()
    raw["deadline"] = datetime(2030, 1, 2, 3, 4, 5).isoformat()
    t = Thread.model_validate_json(Thread.model_validate(raw).model_dump_json())
    assert t.deadline == datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
