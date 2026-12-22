"""The envelope that starts a thread must fit the thread's budget, like every later envelope.

Guards.check_send returned early when there was no thread yet, so a request whose own cost_usd was over
its budget_usd (or over the default thread budget) was accepted and the new thread began over budget.
Every later send on that thread, even one costing nothing, was then refused with 402 budget_exceeded:
the worker could claim the request but never post its result."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, AgentRecord, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


def make_bus(default_budget: float | None = 5.0) -> tuple[Bus, AgentRecord, AgentRecord]:
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"),
              guard_config=GuardConfig(default_thread_budget_usd=default_budget))
    user, _ = bus.register(AgentCard(name="user"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["code.task"]))
    return bus, user, worker


def request(cost: float, budget: float | None = None) -> EnvelopeIn:
    return EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"},
                      cost_usd=cost, budget_usd=budget)


def test_opening_request_over_its_own_budget_is_refused():
    bus, user, _ = make_bus()
    with pytest.raises(GuardError) as e:
        bus.send(user, request(cost=2.0, budget=1.0))
    assert e.value.code == "budget_exceeded" and e.value.status == 402
    assert bus.store.list_threads() == []  # nothing was started


def test_opening_request_over_the_default_budget_is_refused():
    bus, user, _ = make_bus(default_budget=5.0)
    with pytest.raises(GuardError) as e:
        bus.send(user, request(cost=6.0))
    assert e.value.code == "budget_exceeded"
    assert bus.store.list_threads() == []


def test_opening_direct_message_over_budget_is_refused():
    bus, user, worker = make_bus()
    with pytest.raises(GuardError) as e:
        bus.send(user, EnvelopeIn(intent=Intent.propose, to=Address(agent=worker.id), payload={"plan": 1},
                                  cost_usd=0.5, budget_usd=0.25))
    assert e.value.code == "budget_exceeded"


def test_opening_request_within_budget_leaves_room_for_the_result():
    bus, user, worker = make_bus()
    req = bus.send(user, request(cost=0.4, budget=1.0))
    t = bus.get_thread(req.thread_id)
    assert t.spent_usd == pytest.approx(0.4) and t.budget_usd == pytest.approx(1.0)
    bus.claim(worker, t.id)
    bus.send(worker, EnvelopeIn(thread_id=t.id, intent=Intent.result, payload={"code": "a + b"},
                                in_reply_to=req.seq, cost_usd=0.6))
    t = bus.get_thread(t.id)
    assert t.spent_usd == pytest.approx(1.0) and t.message_count >= 2


def test_opening_request_at_exactly_its_budget_is_accepted():
    bus, user, _ = make_bus()
    t = bus.get_thread(bus.send(user, request(cost=1.0, budget=1.0)).thread_id)
    assert t.spent_usd == pytest.approx(1.0)


def test_no_default_budget_means_no_limit_on_the_opening_request():
    bus, user, _ = make_bus(default_budget=None)
    t = bus.get_thread(bus.send(user, request(cost=50.0)).thread_id)
    assert t.budget_usd is None and t.spent_usd == pytest.approx(50.0)
