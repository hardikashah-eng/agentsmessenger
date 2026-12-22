"""Routing a new request ranks agents against the budget the thread will get, the default one included."""

import pytest

from agentsmessenger import AgentCard, Bus, EnvelopeIn, GuardConfig, Intent, Store
from agentsmessenger.guards import NotFound
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address


def make_bus(default_budget: float | None = 5.0) -> Bus:
    return Bus(Store(), guard_config=GuardConfig(default_thread_budget_usd=default_budget),
               market=MarketConfig(explore_rate=0))


def request(budget: float | None = None) -> EnvelopeIn:
    return EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                      payload={"task": "fix the failing test"}, budget_usd=budget)


def test_no_budget_given_skips_agent_priced_over_default_budget():
    bus = make_bus()
    bus.register(AgentCard(name="pricey", capabilities=["code.task"], cost_hint_usd=9.0))
    cheap, _ = bus.register(AgentCard(name="cheap", capabilities=["code.task"], cost_hint_usd=2.0))
    plan = bus.plan_route("human", request())
    assert [c["name"] for c in plan["candidates"]] == ["cheap"]
    tid = bus.send(None, request()).thread_id
    t = bus.get_thread(tid)
    assert t.budget_usd == pytest.approx(5.0) and t.assigned_to == cheap.id


def test_no_budget_given_and_only_agent_over_default_budget_is_refused():
    bus = make_bus()
    bus.register(AgentCard(name="pricey", capabilities=["code.task"], cost_hint_usd=9.0))
    with pytest.raises(NotFound):
        bus.send(None, request())
    assert not bus.store.list_threads()


def test_explicit_budget_and_no_default_still_reach_pricey_agent():
    bus = make_bus()
    pricey, _ = bus.register(AgentCard(name="pricey", capabilities=["code.task"], cost_hint_usd=9.0))
    t = bus.get_thread(bus.send(None, request(budget=20.0)).thread_id)
    assert t.budget_usd == pytest.approx(20.0) and t.assigned_to == pricey.id
    unlimited = make_bus(default_budget=None)
    pricey2, _ = unlimited.register(AgentCard(name="pricey", capabilities=["code.task"], cost_hint_usd=9.0))
    t2 = unlimited.get_thread(unlimited.send(None, request()).thread_id)
    assert t2.budget_usd is None and t2.assigned_to == pricey2.id
