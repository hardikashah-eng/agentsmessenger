"""Every bidder in a sealed auction hears that it lost, even one the ranking left out."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import timedelta

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, ThreadState, utcnow


@pytest.fixture
def market():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0, auction_window_s=10))
    user, _ = bus.register(AgentCard(name="user"))
    workers = [bus.register(AgentCard(name=name, capabilities=["code.task"]))[0] for name in ("a", "b", "c")]
    return bus, user, workers


def _auction(bus, user, budget_usd=None):
    env = bus.send(user, EnvelopeIn(intent="request", to=Address(capability="code.task"), payload={"x": 1},
                                    bidding="auction", budget_usd=budget_usd))
    return env.thread_id


def _spend(bus, user, tid, cost_usd):
    bus.send(user, EnvelopeIn(thread_id=tid, intent="inform", text="paid for a lookup", cost_usd=cost_usd))


def _close(bus):
    bus.tick(utcnow() + timedelta(seconds=11))


def _notices(bus, agent, tid):
    return [d.envelope for d in bus.inbox(agent) if d.envelope.thread_id == tid and d.envelope.to.agent == agent.id
            and d.envelope.payload.get("event") == "not_awarded"]


def test_paused_bidder_hears_it_was_not_awarded(market):
    bus, user, (a, b, c) = market
    tid = _auction(bus, user)
    bus.submit_bid(a, tid, 0.01)
    bus.submit_bid(b, tid, 0.02)
    bus.human_pause_agent(b.id, True)
    _close(bus)
    assert bus.get_thread(tid).assigned_to == a.id
    notes = _notices(bus, b, tid)
    assert len(notes) == 1 and notes[0].payload["reason"] == "paused"
    assert "paused" in notes[0].text
    assert not _notices(bus, a, tid)            # the winner is not told it lost
    assert not _notices(bus, c, tid)            # never bid: nothing to hear about


def test_bidder_over_the_budget_left_hears_why_without_other_bids(market):
    bus, user, (a, b, c) = market
    tid = _auction(bus, user, budget_usd=0.05)
    bus.submit_bid(a, tid, 0.011)
    bus.submit_bid(b, tid, 0.04)                # within budget when bid
    bus.submit_bid(c, tid, 0.02)                # last bid closes it at once: c loses on value
    assert bus.get_thread(tid).assigned_to == a.id
    assert len(_notices(bus, c, tid)) == 1      # already told before this fix
    assert len(_notices(bus, b, tid)) == 1

    tid = _auction(bus, user, budget_usd=0.05)
    bus.submit_bid(a, tid, 0.011)
    bus.submit_bid(b, tid, 0.04)
    _spend(bus, user, tid, 0.02)                # leaves $0.03: b's bid no longer fits
    _close(bus)
    t = bus.get_thread(tid)
    assert t.assigned_to == a.id and t.market["status"] == "awarded"
    notes = _notices(bus, b, tid)
    assert len(notes) == 1 and notes[0].payload["reason"] == "over_budget"
    assert "budget" in notes[0].text
    assert "0.011" not in notes[0].text          # sealed: no rival price
    assert set(notes[0].payload) == {"event", "reason"}


def test_every_bidder_hears_when_no_usable_bid_is_left(market):
    bus, user, (a, b, _) = market
    tid = _auction(bus, user, budget_usd=0.05)
    bus.submit_bid(a, tid, 0.03)
    bus.submit_bid(b, tid, 0.04)
    _spend(bus, user, tid, 0.03)                # leaves $0.02: neither bid fits
    _close(bus)
    t = bus.get_thread(tid)
    assert t.market["status"] == "no_offers" and t.state == ThreadState.waiting_human
    for bidder in (a, b):
        notes = _notices(bus, bidder, tid)
        assert len(notes) == 1 and notes[0].payload["reason"] == "over_budget"


def test_thread_counts_every_notice(market):
    bus, user, (a, b, _) = market
    tid = _auction(bus, user)
    bus.submit_bid(a, tid, 0.01)
    bus.submit_bid(b, tid, 0.02)
    bus.human_pause_agent(b.id, True)
    _close(bus)
    t = bus.get_thread(tid)
    assert t.message_count == len(bus.store.thread_messages(tid))
