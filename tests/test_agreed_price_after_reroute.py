"""The agreed price shown for a task is the one that gets paid, also after an auction winner is replaced."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.costs import agreed_price, cost_label, task_cost
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="auction"))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, cost=None):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost))
    return agent


def ask(bus, user):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"})
    return bus.send(user, env).thread_id


def finish(bus, agent, tid):
    bus.claim(agent, tid)
    bus.send(agent, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}))
    return bus.set_state(agent, tid, ThreadState.done)


def test_next_best_bidder_after_a_failure_shows_and_is_paid_its_own_price():
    bus, user = make_bus()
    cheap = add(bus, "cheap")
    dear = add(bus, "dear")
    tid = ask(bus, user)
    bus.submit_bid(cheap, tid, 0.01)
    bus.submit_bid(dear, tid, 0.03)
    assert bus.get_thread(tid).assigned_to == cheap.id

    bus.claim(cheap, tid)
    t = bus.set_state(cheap, tid, ThreadState.failed, "crashed")  # the next-best bid gets the work
    assert t.assigned_to == dear.id and t.routing["price_usd"] == 0.03
    assert agreed_price(t) == 0.03 and cost_label(t) == "Agreed price $0.03"

    t = finish(bus, dear, tid)
    cost = task_cost(bus.store, t)
    assert cost["paid_usd"] == 0.03 and cost["agreed_price_usd"] == cost["paid_usd"]


def test_award_without_a_price_does_not_hide_the_new_workers_price():
    bus, user = make_bus()
    unpriced = add(bus, "unpriced")
    priced = add(bus, "priced", cost=0.02)
    bus.store.update_reputation(unpriced.id, "code", "worker", good=9, tasks=9)
    tid = ask(bus, user)
    bus.tick_market(utcnow() + timedelta(minutes=5))  # nobody bid: rate cards decide
    t = bus.get_thread(tid)
    assert t.assigned_to == unpriced.id and t.market["award"]["price_usd"] is None
    assert agreed_price(t) is None

    t = bus.assign(tid, "priced")
    assert t.assigned_to == priced.id and t.routing["price_usd"] == 0.02
    assert agreed_price(t) == 0.02 and task_cost(bus.store, t)["agreed_price_usd"] == 0.02
