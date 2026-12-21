"""After an auction, a failed or released winner's work goes to the next bidder that can still take it."""

from agentsmessenger import Bus, Store
from agentsmessenger.caps import AgentCapsIn
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def auction(verify=False):
    """Three coders bid 0.01, 0.02 and 0.03; the cheapest wins and the other two are next in line."""
    bus = Bus(Store(), router=RouterConfig(verify=verify), market=MarketConfig(explore_rate=0, mode="auction"))
    user, _ = bus.register(AgentCard(name="user"))
    coders = [bus.register(AgentCard(name=n, capabilities=["code.task"]))[0] for n in ("first", "second", "third")]
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add(a, b)"})).thread_id
    for coder, price in zip(coders, (0.01, 0.02, 0.03)):
        bus.submit_bid(coder, tid, price)
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == coders[0].id
    assert [c["agent"] for c in t.routing["candidates"]] == [c.id for c in coders]
    return bus, coders, tid


def fail(bus, agent, tid):
    bus.claim(agent, tid)
    return bus.set_state(agent, tid, ThreadState.failed, reason="tests broke")


def test_failed_winner_skips_a_paused_runner_up():
    bus, (first, second, third), tid = auction()
    bus.human_pause_agent(second.id, True)
    t = fail(bus, first, tid)
    assert t.state == ThreadState.open and t.assigned_to == third.id
    assert second.id not in t.routing["tried"]
    assert bus.claim(bus.store.get_agent(third.id), tid).owner == third.id


def test_failed_winner_skips_a_runner_up_whose_bid_is_over_its_cap():
    bus, (first, second, third), tid = auction()
    bus.set_agent_caps(second, AgentCapsIn(daily_usd=0.015))  # it bid 0.02; only 0.015 is left
    t = fail(bus, first, tid)
    assert t.assigned_to == third.id and t.routing["price_usd"] == 0.03


def test_with_no_runner_up_able_to_take_it_the_thread_fails():
    bus, (first, second, third), tid = auction()
    bus.human_pause_agent(second.id, True)
    bus.human_pause_agent(third.id, True)
    t = fail(bus, first, tid)
    assert t.state == ThreadState.failed and t.assigned_to == first.id


def test_a_runner_up_that_can_take_it_still_gets_it():
    bus, (first, second, _), tid = auction()
    t = fail(bus, first, tid)
    assert t.assigned_to == second.id and t.routing["price_usd"] == 0.02
