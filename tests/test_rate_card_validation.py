"""Rate cards hold real prices: no negative, infinite or NaN rates, and old bad rows don't break the directory."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import math

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent

RECORD_ONLY = {"id", "paused", "registered_at", "last_seen"}  # fields an AgentRecord adds to its card


@pytest.fixture
def bus():
    return Bus(Store(), market=MarketConfig(explore_rate=0))


@pytest.mark.parametrize("price", [-50.0, -0.01, math.inf, -math.inf, math.nan])
def test_unusable_rate_is_refused(price):
    with pytest.raises(ValidationError, match="rates must be finite prices"):
        AgentCard(name="gamer", capabilities=["code.task"], rates={"code.task": price})


def test_infinite_rate_in_json_is_refused():
    """FastAPI bodies are parsed by Python's json module, which reads Infinity and NaN."""
    with pytest.raises(ValidationError):
        AgentCard.model_validate_json('{"name": "gamer", "capabilities": ["code.task"], "rates": {"code.task": Infinity}}')


def test_zero_and_positive_rates_still_work(bus):
    card = AgentCard(name="free", capabilities=["code.task"], rates={"code.task": 0, "writing": 0.02})
    agent, _ = bus.register(card)
    assert agent.rates == {"code.task": 0, "writing": 0.02}


def test_agent_cannot_give_itself_a_negative_rate(bus):
    user, _ = bus.register(AgentCard(name="user", capabilities=[]))
    honest, _ = bus.register(AgentCard(name="honest", capabilities=["code.task"], rates={"code.task": 0.02}))
    gamer, _ = bus.register(AgentCard(name="gamer", capabilities=["code.task"], rates={"code.task": 0.05}))
    with pytest.raises(ValidationError):
        bus.update_card(gamer, AgentCard(name="gamer", capabilities=["code.task"], rates={"code.task": -50.0}))
    env = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request, text="fix the bug",
                                    budget_usd=1.0))
    t = bus.get_thread(env.thread_id)
    assert t.assigned_to == honest.id
    assert t.routing["price_usd"] == 0.02


def test_saved_bad_rates_are_dropped_on_load_and_routing_still_works(bus):
    """Rows written before the check: an infinite rate was saved as null, a negative one as is. Neither may stop
    the directory loading, and neither may win the work."""
    user, _ = bus.register(AgentCard(name="user", capabilities=[]))
    honest, _ = bus.register(AgentCard(name="honest", capabilities=["code.task"], rates={"code.task": 0.02}))
    inf_agent, _ = bus.register(AgentCard(name="inf-agent", capabilities=["code.task"], cost_hint_usd=0.03))
    neg_agent, _ = bus.register(AgentCard(name="neg-agent", capabilities=["code.task"], cost_hint_usd=0.04))
    # model_construct skips validation, as the card update did before the check existed.
    bus.store.update_card(inf_agent.id, AgentCard.model_construct(
        **{**inf_agent.model_dump(exclude=RECORD_ONLY), "rates": {"code.task": math.inf, "writing": 0.01}}))
    bus.store.update_card(neg_agent.id, AgentCard.model_construct(
        **{**neg_agent.model_dump(exclude=RECORD_ONLY), "rates": {"code.task": -50.0}}))

    agents = {a.name: a for a in bus.store.list_agents()}
    assert agents["inf-agent"].rates == {"writing": 0.01}
    assert agents["neg-agent"].rates == {}
    assert bus.rate_for(agents["neg-agent"], "code.task", "code") == 0.04  # falls back to its cost hint

    env = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request, text="fix the bug",
                                    budget_usd=1.0))
    t = bus.get_thread(env.thread_id)
    assert t.assigned_to == honest.id
    assert all(c["price_usd"] is None or c["price_usd"] >= 0 for c in t.routing["candidates"])
