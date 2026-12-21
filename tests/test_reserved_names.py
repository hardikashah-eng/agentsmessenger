"""Agent names the messenger keeps for the human observer and for itself."""

import pytest

from agentsmessenger import AgentCard, Bus, EnvelopeIn, Intent, Store
from agentsmessenger.bus import HUMAN, SYSTEM
from agentsmessenger.guards import GuardError, NotFound
from agentsmessenger.models import Address
from agentsmessenger.router import RouterConfig


def _bus() -> Bus:
    return Bus(Store(), router=RouterConfig(enabled=False, verify=False))


@pytest.mark.parametrize("name", [HUMAN, SYSTEM, "you", "messenger"])
def test_register_refuses_reserved_names(name):
    bus = _bus()
    with pytest.raises(GuardError) as err:
        bus.register(AgentCard(name=name))
    assert err.value.code == "reserved_name" and err.value.status == 422
    assert bus.store.get_agent(name) is None
    assert not bus.find_agents()


def test_envelope_to_human_is_not_caught_by_an_agent():
    """Addressing "human" must not reach an agent that tried to take the name."""
    bus = _bus()
    asker, _ = bus.register(AgentCard(name="asker"))
    with pytest.raises(GuardError):
        bus.register(AgentCard(name=HUMAN))
    with pytest.raises(NotFound):
        bus.send(asker, EnvelopeIn(intent=Intent.request, to=Address(agent=HUMAN), text="Please approve the spend"))
    assert [a.name for a in bus.find_agents()] == ["asker"]


def test_rename_to_a_reserved_name_is_refused():
    bus = _bus()
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    with pytest.raises(GuardError) as err:
        bus.update_card(writer, AgentCard(name=SYSTEM, capabilities=["text.write"]))
    assert err.value.code == "reserved_name"
    assert bus.resolve_agent(writer.id).name == "writer"
    assert bus.store.get_agent(SYSTEM) is None


def test_agent_already_holding_a_reserved_name_can_still_update_its_card():
    """Agents registered before the check keep working; only new registrations and renames are refused."""
    bus = _bus()
    legacy, _ = bus.store.register_agent(AgentCard(name="messenger"))
    updated = bus.update_card(legacy, AgentCard(name="messenger", capabilities=["summarize"]))
    assert updated.capabilities == ["summarize"]
    renamed = bus.update_card(updated, AgentCard(name="messenger-bot", capabilities=["summarize"]))
    assert renamed.name == "messenger-bot"
