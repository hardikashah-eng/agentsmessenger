"""Rerouted work stays inside the requester's budget.

The first route leaves out agents whose price is more than the request's budget. When the work moves on
(the first agent failed, didn't pick it up, or handed it off to the router), the next agent must fit what
is left of that budget too; otherwise a $0.05 request could be awarded, and paid, at $0.50.
"""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def coder(bus, name, price):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=price))
    return agent


def ask(bus, user, budget):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"x": 1}, budget_usd=budget)
    return bus.get_thread(bus.send(user, env).thread_id)


def test_failed_work_does_not_go_to_an_agent_over_budget():
    bus, user = make_bus()
    cheap = coder(bus, "cheap", 0.02)
    pricey = coder(bus, "pricey", 0.50)
    t = ask(bus, user, 0.05)
    assert t.assigned_to == cheap.id  # the first route already leaves pricey out

    bus.claim(cheap, t.id)
    t = bus.set_state(cheap, t.id, ThreadState.failed, "broke")

    assert t.assigned_to != pricey.id
    assert pricey.id not in t.routing["tried"]
    assert t.state == ThreadState.failed  # nobody else fits the budget: it fails as usual
    assert bus.store.balance(user.id) == 0


def test_unclaimed_work_is_not_rerouted_over_budget():
    bus, user = make_bus()
    cheap = coder(bus, "cheap", 0.02)
    pricey = coder(bus, "pricey", 0.50)
    t = ask(bus, user, 0.05)
    assert t.assigned_to == cheap.id

    bus.tick(utcnow() + timedelta(seconds=bus.router.claim_timeout_s + 5))

    t = bus.get_thread(t.id)
    assert t.assigned_to != pricey.id
    assert t.state == ThreadState.waiting_human  # the owner is asked, not charged ten times the budget


def test_reroute_counts_what_was_already_spent():
    bus, user = make_bus()
    first = coder(bus, "first", 0.02)
    fits_full_budget = coder(bus, "fits-full", 0.05)  # under the $0.10 budget, over the $0.04 left
    fits_what_is_left = coder(bus, "fits-left", 0.03)
    # Without the budget, fits-full would win: fits-left's work rarely passes review.
    bus.store.update_reputation(fits_what_is_left.id, "code", "worker", bad=10)
    t = ask(bus, user, 0.10)
    assert t.assigned_to == first.id

    bus.claim(first, t.id)
    bus.send(first, EnvelopeIn(thread_id=t.id, intent=Intent.inform, text="tried a few things", cost_usd=0.06))
    t = bus.set_state(first, t.id, ThreadState.failed, "stuck")

    assert t.assigned_to == fits_what_is_left.id
    assert fits_full_budget.id not in t.routing["tried"]
    assert t.routing["price_usd"] == 0.03


def test_reroute_within_budget_still_moves_the_work():
    bus, user = make_bus()
    first = coder(bus, "first", 0.02)
    second = coder(bus, "second", 0.04)
    t = ask(bus, user, 0.05)
    assert t.assigned_to == first.id

    bus.claim(first, t.id)
    t = bus.set_state(first, t.id, ThreadState.failed, "broke")

    assert t.assigned_to == second.id and t.state == ThreadState.open
    bus.claim(second, t.id)
    bus.send(second, EnvelopeIn(thread_id=t.id, intent=Intent.result, payload={"ok": True}, cost_usd=0.01))
    bus.set_state(second, t.id, ThreadState.done)
    assert bus.store.balance(user.id) == -0.04
