"""The per-agent, per-minute send quota counts accepted sends only.

A send the bus refuses (paused or closed thread, cost cap, ...) must not use up the quota,
or an agent retrying on a paused thread locks itself out of every other thread for a minute.
"""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import AgentCapsIn
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig

LIMIT = 3


def make_bus():
    bus = Bus(Store(), router=RouterConfig(enabled=False, verify=False), market=MarketConfig(explore_rate=0),
              guard_config=GuardConfig(max_messages_per_agent_per_minute=LIMIT, default_thread_budget_usd=None))
    sender, _ = bus.register(AgentCard(name="sender"))
    bus.register(AgentCard(name="peer", capabilities=["chat"]))
    return bus, sender


def open_thread(bus, sender):
    return bus.send(sender, EnvelopeIn(intent=Intent.request, to=Address(capability="chat"), text="hi")).thread_id


def note(bus, sender, tid, cost=0.0):
    return bus.send(sender, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="still here", cost_usd=cost))


def test_sends_refused_on_a_paused_thread_do_not_use_up_the_quota():
    bus, sender = make_bus()
    paused = open_thread(bus, sender)           # 1 accepted send
    bus.human_pause_thread(paused, True, "observer is looking")
    for _ in range(LIMIT * 3):                  # an agent retrying against a paused thread
        with pytest.raises(GuardError) as e:
            note(bus, sender, paused)
        assert e.value.code == "thread_paused"
    other = open_thread(bus, sender)            # 2 accepted sends: still under the limit
    note(bus, sender, other)                    # 3 accepted sends: exactly at the limit
    with pytest.raises(GuardError) as e:
        note(bus, sender, other)
    assert e.value.code == "rate_limited"


def test_sends_refused_by_a_cost_cap_do_not_use_up_the_quota():
    bus, sender = make_bus()
    tid = open_thread(bus, sender)
    bus.set_agent_caps(sender, AgentCapsIn(daily_usd=0.01))
    for _ in range(LIMIT * 2):
        with pytest.raises(GuardError) as e:
            note(bus, sender, tid, cost=1.0)
        assert e.value.code == "cost_cap_reached"
    note(bus, sender, tid)
    note(bus, sender, tid)


def test_accepted_sends_are_still_limited_and_take_precedence_over_other_refusals():
    bus, sender = make_bus()
    tid = open_thread(bus, sender)
    note(bus, sender, tid)
    note(bus, sender, tid)
    with pytest.raises(GuardError) as e:
        note(bus, sender, tid)
    assert e.value.code == "rate_limited"
    bus.human_pause_thread(tid, True)
    with pytest.raises(GuardError) as e:      # over the quota: rate_limited is still answered first
        note(bus, sender, tid)
    assert e.value.code == "rate_limited"
