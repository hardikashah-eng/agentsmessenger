"""Cost caps decide on unrounded spend: rounding `left_usd` for display must not move a hard cap."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import AgentCapsIn
from agentsmessenger.guards import GuardError
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent


@pytest.fixture
def bus():
    b = Bus(Store())
    b.register(AgentCard(name="peer"))
    return b


def capped_agent(bus, name, daily=1.0):
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"]))
    bus.set_agent_caps(agent, AgentCapsIn(daily_usd=daily))
    return agent


def post(bus, agent, cost):
    """A costed note from the agent to a peer, on a new thread."""
    peer = bus.resolve_agent("peer")
    return bus.send(agent, EnvelopeIn(intent=Intent.inform, to=Address(agent=peer.id), text="note", cost_usd=cost))


def test_spend_cannot_pass_a_cap_by_less_than_the_rounding_step(bus):
    coder = capped_agent(bus, "coder")
    post(bus, coder, 4e-7)  # $0.9999996 left, shown as $1.00
    assert bus.cap_status(coder)["left_usd"] == 1.0
    with pytest.raises(GuardError) as e:
        post(bus, coder, 1.0)  # would record $1.0000004 against a $1.00 cap
    assert e.value.code == "cost_cap_reached" and e.value.status == 402
    assert bus.store.spent_on(coder.id, bus.cap_status(coder)["day"]) == pytest.approx(4e-7, abs=1e-12)


def test_a_message_that_fits_exactly_is_accepted(bus):
    coder = capped_agent(bus, "coder")
    post(bus, coder, 6e-7)  # $0.9999994 left, shown as $0.999999
    post(bus, coder, 1.0 - 6e-7)
    st = bus.cap_status(coder)
    assert st["capped"] and st["spent_today_usd"] == 1.0


def test_capped_and_can_take_work_agree_just_under_a_cap(bus):
    coder = capped_agent(bus, "coder")
    post(bus, coder, 1.0 - 4e-7)  # $0.0000004 left, shown as $0.00
    st = bus.cap_status(coder)
    assert not st["capped"] and st["left_usd"] == 0.0
    assert bus.can_take_work(coder)  # not capped, so it may still take work that fits
    assert not bus.can_take_work(coder, 0.01)
    post(bus, coder, 4e-7)  # what is left still goes through
    assert bus.cap_status(coder)["capped"] and not bus.can_take_work(coder)


def test_the_messenger_wide_cap_is_held_exactly_too(bus):
    bus.set_messenger_cap(1.0)
    first, _ = bus.register(AgentCard(name="first", capabilities=["code.task"]))
    second, _ = bus.register(AgentCard(name="second", capabilities=["code.task"]))
    post(bus, first, 4e-7)
    with pytest.raises(GuardError):
        post(bus, second, 1.0)
    post(bus, second, 1.0 - 4e-7)
    assert bus.caps_overview()["messenger"]["capped"]
