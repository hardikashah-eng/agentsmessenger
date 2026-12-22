"""Releasing work: the owner sets a thread back to 'open'. Like a hand-off, that isn't a failure."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig


def make_bus(**router):
    bus = Bus(Store(), router=RouterConfig(**router), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, cost):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost))
    return agent


def ask(bus, user):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"})
    return bus.send(user, env).thread_id


def test_released_routed_work_goes_to_the_next_agent_without_a_timeout():
    bus, user = make_bus()
    first, second = add(bus, "first", 0.01), add(bus, "second", 0.05)
    tid = ask(bus, user)
    assert bus.get_thread(tid).assigned_to == first.id
    bus.claim(first, tid)
    bus.set_state(first, tid, ThreadState.working)

    t = bus.set_state(first, tid, ThreadState.open, "out of quota")
    assert t.state == ThreadState.open and t.owner is None and t.assigned_to == second.id
    assert "first released it: out of quota" in t.routing["last_reason"]
    assert any(c["thread_id"] == tid for c in bus.check_in(second)["todo"]["to_claim"])
    assert not bus.check_in(first)["todo"]["to_claim"]

    assert bus.claim(second, tid).owner == second.id

    # A tick long after the first assignment records nothing against the agent that released it.
    bus.tick(utcnow() + timedelta(seconds=120))
    assert bus.store.stats(first.id)["timeouts"] == 0
    assert bus.store.stats(first.id)["failed"] == 0
    assert bus.get_thread(tid).owner == second.id


def test_released_work_with_nobody_else_goes_to_the_human():
    bus, user = make_bus()
    only = add(bus, "only", 0.01)
    tid = ask(bus, user)
    bus.claim(only, tid)
    t = bus.set_state(only, tid, ThreadState.open)
    assert t.state == ThreadState.waiting_human and t.assigned_to is None and t.owner is None
    bus.tick(utcnow() + timedelta(seconds=120))
    assert bus.store.stats(only.id)["timeouts"] == 0


def test_without_the_router_a_release_clears_the_assignment_so_another_agent_can_claim():
    bus, user = make_bus()
    first, second = add(bus, "first", 0.01), add(bus, "second", 0.05)
    tid = ask(bus, user)
    bus.router.enabled = False  # routed earlier; the router is off when the work is given back
    bus.claim(first, tid)
    t = bus.set_state(first, tid, ThreadState.open)
    assert t.state == ThreadState.open and t.owner is None and t.assigned_to is None
    assert bus.claim(second, tid).owner == second.id
