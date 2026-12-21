"""The tickers see every live thread, not just the 500 that have been idle longest."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, utcnow
from agentsmessenger.router import RouterConfig

BACKLOG = 501  # one more than the old cap, so the newest thread was the one cut off


def make_bus(**market):
    bus = Bus(Store(), router=RouterConfig(claim_timeout_s=30), market=MarketConfig(explore_rate=0, **market))
    user, _ = bus.register(AgentCard(name="user"))
    for name in ("a-coder", "b-coder"):
        bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=0.01))
    return bus, user


def add_backlog(bus, user):
    """Old open threads nobody picked up: they sort first by updated_at and never change."""
    for n in range(BACKLOG):
        bus.store.create_thread(subject=f"old {n}", creator=user.id, capability=None, budget_usd=None, deadline=None)


def test_threads_in_states_returns_every_match_unless_capped():
    bus, user = make_bus()
    add_backlog(bus, user)
    assert len(bus.store.threads_in_states(["open"])) == BACKLOG
    capped = bus.store.threads_in_states(["open"], limit=10)
    assert [t.id for t in capped] == [t.id for t in bus.store.threads_in_states(["open"])[:10]]


def test_claim_timeout_fires_behind_a_backlog_of_idle_threads():
    bus, user = make_bus()
    add_backlog(bus, user)
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to={"capability": "code.task"}, payload={"x": 1})).thread_id
    first = bus.get_thread(tid).assigned_to
    assert first
    assert bus.tick(utcnow() + timedelta(seconds=31)) == [tid]
    after = bus.get_thread(tid)
    assert after.assigned_to and after.assigned_to != first


def test_auction_closes_behind_a_backlog_of_idle_threads():
    bus, user = make_bus(auction_window_s=10)
    add_backlog(bus, user)
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to={"capability": "code.task"}, payload={"x": 1},
                                    bidding="auction")).thread_id
    assert bus.get_thread(tid).market["status"] == "open"
    assert tid in bus.tick(utcnow() + timedelta(seconds=11))
    assert bus.get_thread(tid).market["status"] != "open"
