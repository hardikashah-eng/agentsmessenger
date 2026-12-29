"""The assign box respects cost caps when the owner names an agent ("@coder fix it").

The router never offers work to an agent at a cost cap, a capped agent can't claim, and the observer's
Assign refuses one. Naming the agent in the assign box used to skip that check: the preview said
"Goes to coder" and the task was routed to an agent that could not take it.
"""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import AgentCapsIn
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.plain_ask import AskBody, preview, send
from agentsmessenger.router import RouterConfig


def make_bus(daily_cap=None):
    return Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0),
               guard_config=GuardConfig(daily_cap_usd=daily_cap))


def add(bus, name, cost):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost, vendor="test"))
    return agent


def spend(bus, agent, cost):
    """Have the agent finish one task it was given by name, reporting this cost."""
    tid = send(bus, AskBody(text=f"@{agent.name} fix the login bug"))["thread_id"]
    bus.claim(agent, tid)
    bus.send(agent, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}, cost_usd=cost))
    bus.set_state(agent, tid, ThreadState.done)


def test_naming_an_agent_at_its_daily_cap_is_refused_and_nothing_is_sent():
    bus = make_bus()
    coder = add(bus, "coder", 0.02)
    add(bus, "backup", 0.05)
    bus.set_agent_caps(coder, AgentCapsIn(daily_usd=0))

    seen = preview(bus, AskBody(text="@coder fix the login bug"))
    assert seen["ok"] is False and seen["who"] is None
    assert "daily cost cap" in seen["summary"]

    with pytest.raises(GuardError) as e:
        send(bus, AskBody(text="@coder fix the login bug"))
    assert e.value.code == "cost_cap_reached" and e.value.status == 409
    assert "coder reached its daily cost cap" in e.value.message
    assert not bus.store.list_threads()


def test_naming_an_agent_whose_price_is_more_than_it_has_left_is_refused():
    bus = make_bus()
    coder = add(bus, "coder", 0.02)
    bus.set_agent_caps(coder, AgentCapsIn(daily_usd=0.05))
    spend(bus, coder, 0.04)  # $0.01 left; its price is $0.02

    with pytest.raises(GuardError) as e:
        send(bus, AskBody(text="@coder fix the signup bug"))
    assert e.value.code == "cost_cap_reached"
    assert "$0.02" in e.value.message and "$0.01" in e.value.message
    # Only the finished task (the 80% cap warning to the owner is a thread of its own).
    assert len([t for t in bus.store.list_threads() if not t.blackboard.get("cap_warning")]) == 1


def test_the_spending_cap_for_all_agents_also_applies():
    bus = make_bus(daily_cap=0.03)
    coder = add(bus, "coder", 0.02)
    spend(bus, coder, 0.03)

    seen = preview(bus, AskBody(text="@coder fix the signup bug"))
    assert seen["ok"] is False and "today's spending cap" in seen["summary"]


def test_an_agent_under_its_cap_still_gets_the_work():
    bus = make_bus()
    coder = add(bus, "coder", 0.02)
    bus.set_agent_caps(coder, AgentCapsIn(daily_usd=1.0))

    seen = preview(bus, AskBody(text="@coder fix the login bug"))
    assert seen["ok"] is True and seen["who"] == "coder"
    tid = send(bus, AskBody(text="@coder fix the login bug"))["thread_id"]
    assert bus.get_thread(tid).assigned_to == coder.id
