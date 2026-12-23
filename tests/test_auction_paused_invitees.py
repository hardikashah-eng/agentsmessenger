"""An auction doesn't wait out its window for invited agents that were paused and so can't bid."""

from datetime import timedelta

from agentsmessenger import AgentCard, Bus, EnvelopeIn, Intent, Store, ThreadState
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, utcnow


def auction():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0, auction_window_s=60))
    user, _ = bus.register(AgentCard(name="user"))
    a, _ = bus.register(AgentCard(name="a", capabilities=["code.task"], rates={"code.task": 0.02}))
    b, _ = bus.register(AgentCard(name="b", capabilities=["code.task"], rates={"code.task": 0.04}))
    env = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request, payload={"x": 1},
                                    bidding="auction"))
    t = bus.get_thread(env.thread_id)
    assert set(t.market["invited"]) == {a.id, b.id} and t.market["status"] == "open"
    return bus, t.id, a, b


def test_waits_for_an_active_invitee():
    bus, tid, a, _ = auction()
    bus.submit_bid(bus.store.get_agent(a.id), tid, 0.02)
    assert bus.get_thread(tid).market["status"] == "open"   # b can still bid
    assert bus.tick(utcnow() + timedelta(seconds=5)) == []


def test_closes_on_the_last_bid_when_the_rest_are_paused():
    bus, tid, a, b = auction()
    bus.human_pause_agent(b.id, True)
    bus.submit_bid(bus.store.get_agent(a.id), tid, 0.03)
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == a.id
    assert t.market["award"]["source"] == "bids"


def test_tick_closes_once_the_only_holdout_is_paused():
    bus, tid, a, b = auction()
    bus.submit_bid(bus.store.get_agent(a.id), tid, 0.03)
    bus.human_pause_agent(b.id, True)
    assert bus.tick(utcnow() + timedelta(seconds=5)) == [tid]   # well inside the 60 s window
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == a.id


def test_all_invitees_paused_goes_to_a_human_without_waiting():
    bus, tid, a, b = auction()
    bus.human_pause_agent(a.id, True)
    bus.human_pause_agent(b.id, True)
    assert bus.tick(utcnow() + timedelta(seconds=5)) == [tid]
    t = bus.get_thread(tid)
    assert t.market["status"] == "no_offers" and t.state == ThreadState.waiting_human
