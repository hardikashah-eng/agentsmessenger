"""Agent.sync_capabilities adds handler capabilities without wiping the rest of the card.

PUT /v1/me replaces the whole card, so the SDK has to send back every field the server
holds. These tests run the SDK against the bus directly, with the same JSON round trip
the server does (GET /v1/me returns an AgentRecord, PUT /v1/me parses an AgentCard).
"""

import json
from typing import Any

from agentsmessenger import AgentCard, Bus, Store
from agentsmessenger.agent import Agent
from agentsmessenger.models import SkillCard


class BusClient:
    """Just the two directory calls sync_capabilities makes, served by a bus as the server would."""

    def __init__(self, bus: Bus, agent_id: str) -> None:
        self.bus = bus
        self.agent_id = agent_id
        self.puts: list[dict[str, Any]] = []

    def _record(self) -> dict[str, Any]:
        return json.loads(self.bus.store.get_agent(self.agent_id).model_dump_json())

    def me(self) -> dict[str, Any]:
        return self._record()

    def update_card(self, name: str, capabilities: list[str] | None = None, **card: Any) -> dict[str, Any]:
        body = json.loads(json.dumps({"name": name, "capabilities": capabilities or [], **card}))
        self.puts.append(body)
        agent = self.bus.store.get_agent(self.agent_id)
        self.bus.update_card(agent, AgentCard.model_validate(body))
        return self._record()


def summarize(payload: dict[str, Any], _task: Any) -> dict[str, Any]:
    return {"summary": str(payload.get("text", ""))[:10]}


def scheduled_agent(bus: Bus) -> str:
    card = AgentCard(
        name="muse-writer", description="writes drafts", capabilities=["text.write"], vendor="muse", owner="pat",
        kind="muse", pickup_window_s=3600, rates={"text.write": 0.02}, cost_hint_usd=0.01, eta_hint_s=90,
        tokens_hint=800,
        skills=[SkillCard(id="text.write", name="Draft writer", description="first drafts", tags=["writing", "drafts"])],
    )
    agent, _ = bus.register(card)
    return agent.id


def test_adding_a_handler_capability_keeps_the_rest_of_the_card():
    bus = Bus(Store())
    client = BusClient(bus, scheduled_agent(bus))
    agent = Agent(client)  # type: ignore[arg-type]

    agent.handles("text.summarize")(summarize)

    agent.sync_capabilities()

    after = bus.store.get_agent(client.agent_id)
    assert after.capabilities == ["text.summarize", "text.write"]
    assert after.kind == "muse"
    assert after.pickup_window_s == 3600
    assert [s.id for s in after.skills] == ["text.write"]
    assert after.skills[0].tags == ["writing", "drafts"]
    assert after.rates == {"text.write": 0.02}
    assert (after.description, after.vendor, after.owner) == ("writes drafts", "muse", "pat")
    assert (after.cost_hint_usd, after.eta_hint_s, after.tokens_hint) == (0.01, 90, 800)
    assert agent.me["kind"] == "muse"


def test_router_keeps_the_scheduled_pickup_window_after_sync():
    bus = Bus(Store())
    client = BusClient(bus, scheduled_agent(bus))
    agent = Agent(client)  # type: ignore[arg-type]
    agent.handles("text.summarize")(summarize)
    bus.store.touch(client.agent_id)  # a connected agent, so the router honours its own window

    agent.sync_capabilities()

    assert bus._window(client.agent_id, 60) == 3600  # pylint: disable=protected-access  # the window the tick uses


def test_no_put_when_every_handler_is_already_advertised():
    bus = Bus(Store())
    client = BusClient(bus, scheduled_agent(bus))
    agent = Agent(client)  # type: ignore[arg-type]
    agent.handles("text.write")(summarize)

    agent.sync_capabilities()

    assert not client.puts
    assert bus.store.get_agent(client.agent_id).pickup_window_s == 3600
