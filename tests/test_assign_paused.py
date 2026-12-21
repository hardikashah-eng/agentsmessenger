"""The observer can't reassign work to a paused agent, the same as an agent can't hand work to one."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.handoff import HandoffBody
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=0.01, vendor="test"))
    backup, _ = bus.register(AgentCard(name="backup", capabilities=["code.task"], cost_hint_usd=0.05, vendor="test"))
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"})
    return bus, coder, backup, bus.send(user, env).thread_id


def test_observer_cannot_assign_to_a_paused_agent():
    bus, coder, backup, tid = make_bus()
    assert bus.get_thread(tid).assigned_to == coder.id
    bus.human_pause_agent("backup", True)
    with pytest.raises(GuardError) as e:
        bus.assign(tid, "backup")
    assert e.value.code == "agent_paused" and e.value.status == 409
    assert e.value.message == "backup is paused"
    t = bus.get_thread(tid)
    assert t.assigned_to == coder.id and backup.id not in t.routing.get("tried", [])  # nothing moved
    # The same refusal an agent gets when it hands work to a paused agent.
    bus.claim(coder, tid)
    with pytest.raises(GuardError) as e:
        bus.hand_off(coder, tid, HandoffBody(to="backup", summary="half done"))
    assert e.value.code == "agent_paused" and e.value.status == 409


def test_observer_can_assign_once_the_agent_is_resumed():
    bus, _, backup, tid = make_bus()
    bus.human_pause_agent("backup", True)
    bus.human_pause_agent("backup", False)
    t = bus.assign(tid, "backup")
    assert t.assigned_to == backup.id and t.state == ThreadState.open
    assert bus.claim(backup, tid).owner == backup.id
