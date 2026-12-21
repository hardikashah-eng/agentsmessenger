"""Pausing an agent moves the work routed to it but not yet claimed, instead of letting it time out."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig


def make_bus(enabled=True):
    bus = Bus(Store(), router=RouterConfig(enabled=enabled, verify=False),
              market=MarketConfig(explore_rate=0, mode="instant"))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, cost):
    a, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost))
    return a


def ask(bus, user):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"})
    return bus.send(user, env).thread_id


def events(bus, tid):
    return [m.payload.get("event") for m in bus.store.thread_messages(tid)]


def test_pausing_moves_unclaimed_work_at_once_and_counts_no_timeout():
    bus, user = make_bus()
    first, backup = add(bus, "first", 0.01), add(bus, "backup", 0.02)
    tid = ask(bus, user)
    assert bus.get_thread(tid).assigned_to == first.id

    bus.human_pause_agent("first", True)
    t = bus.get_thread(tid)
    assert t.assigned_to == backup.id and t.state == ThreadState.open
    assert t.routing["last_reason"] == "first was paused"
    assert "rerouted" in events(bus, tid)

    bus.tick(utcnow() + timedelta(seconds=120))  # well past first's pickup window: nothing to hold against it
    assert bus.store.stats(first.id)["timeouts"] == 0
    assert bus.store.reputation(first.id, t.kind or "general")["failed"] == 0


def test_claimed_work_stays_with_the_paused_agent():
    bus, user = make_bus()
    first = add(bus, "first", 0.01)
    add(bus, "backup", 0.02)
    tid = ask(bus, user)
    bus.claim(first, tid)
    bus.human_pause_agent("first", True)
    t = bus.get_thread(tid)
    assert t.owner == first.id and t.state == ThreadState.claimed and "rerouted" not in events(bus, tid)


def test_with_nobody_else_the_owner_is_asked_now():
    bus, user = make_bus()
    add(bus, "only", 0.01)
    tid = ask(bus, user)
    bus.human_pause_agent("only", True)
    t = bus.get_thread(tid)
    assert t.state == ThreadState.waiting_human and t.assigned_to is None
    assert "escalated" in events(bus, tid)


def test_pausing_twice_or_resuming_moves_nothing():
    bus, user = make_bus()
    add(bus, "first", 0.01)
    backup = add(bus, "backup", 0.02)
    tid = ask(bus, user)
    bus.human_pause_agent("first", True)
    bus.human_pause_agent("first", True)
    bus.human_pause_agent("first", False)
    assert bus.get_thread(tid).assigned_to == backup.id
    assert events(bus, tid).count("rerouted") == 1


def test_without_the_router_pausing_only_pauses():
    bus, user = make_bus(enabled=False)
    add(bus, "first", 0.01)
    tid = ask(bus, user)
    before = bus.get_thread(tid)
    assert bus.human_pause_agent("first", True).paused
    after = bus.get_thread(tid)
    assert after.assigned_to == before.assigned_to and after.state == before.state
