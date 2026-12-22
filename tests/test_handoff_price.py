"""A handoff to a named agent must fit the requester's budget and the agent's cost caps, as a routed pick must."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import AgentCapsIn
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.handoff import HandoffBody
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def make_bus(default_budget=5.0):
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"),
              guard_config=GuardConfig(default_thread_budget_usd=default_budget))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, cost=None, rates=None):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost, vendor="test",
                                      rates=rates or {}))
    return agent


def start(bus, user, worker, budget=None):
    """The user asks; the worker is routed the work and claims it."""
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add(a, b)"}, budget_usd=budget)).thread_id
    assert bus.get_thread(tid).assigned_to == worker.id
    bus.claim(worker, tid)
    return tid


def refused(bus, worker, tid, to):
    with pytest.raises(GuardError) as e:
        bus.hand_off(worker, tid, HandoffBody(to=to, summary="half done"))
    t = bus.get_thread(tid)
    assert t.owner == worker.id and t.state == ThreadState.claimed  # nothing moved
    assert not t.routing.get("handoffs")
    return e.value


def test_handoff_to_an_agent_priced_above_the_budget_is_refused():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.5)
    add(bus, "pricey", cost=3.0)
    tid = start(bus, user, coder, budget=1.0)
    err = refused(bus, coder, tid, "pricey")
    assert err.code == "over_budget" and err.status == 422
    assert "$3.00" in err.message and "$1.00 left" in err.message


def test_the_budget_left_counts_what_was_already_spent():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.1)
    add(bus, "mid", cost=0.5)
    cheap = add(bus, "cheap", cost=0.3)
    tid = start(bus, user, coder, budget=1.0)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="halfway", cost_usd=0.6))
    err = refused(bus, coder, tid, "mid")  # $0.50 fits the $1 budget, not the $0.40 left of it
    assert err.code == "over_budget" and "$0.40 left" in err.message
    t = bus.hand_off(coder, tid, HandoffBody(to="cheap", summary="half done"))
    assert t.assigned_to == cheap.id and t.routing["price_usd"] == 0.3


def test_the_default_thread_budget_applies_when_the_request_names_none():
    bus, user = make_bus(default_budget=5.0)
    coder = add(bus, "coder", cost=0.5)
    add(bus, "expert", cost=9.0)
    tid = start(bus, user, coder)
    assert bus.get_thread(tid).budget_usd == 5.0
    assert refused(bus, coder, tid, "expert").code == "over_budget"


def test_the_agents_rate_card_is_its_price_not_only_its_cost_hint():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.5)
    add(bus, "specialist", cost=0.1, rates={"code.task": 4.0})
    tid = start(bus, user, coder, budget=2.0)
    err = refused(bus, coder, tid, "specialist")
    assert err.code == "over_budget" and "$4.00" in err.message


def test_with_no_budget_any_price_is_accepted():
    bus, user = make_bus(default_budget=None)
    coder = add(bus, "coder", cost=0.5)
    pricey = add(bus, "pricey", cost=30.0)
    tid = start(bus, user, coder)
    assert bus.get_thread(tid).budget_usd is None
    t = bus.hand_off(coder, tid, HandoffBody(to="pricey", summary="half done"))
    assert t.assigned_to == pricey.id and t.state == ThreadState.open


def test_handoff_to_an_agent_whose_price_is_more_than_its_cap_leaves_is_refused():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.5)
    capped = add(bus, "capped", cost=3.0)
    bus.set_agent_caps(capped, AgentCapsIn(daily_usd=1.0))
    tid = start(bus, user, coder, budget=100.0)
    err = refused(bus, coder, tid, "capped")
    assert err.code == "cost_cap_reached" and err.status == 409
    assert "more than it has left under its cost cap" in err.message
