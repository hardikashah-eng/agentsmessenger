"""Cost and ETA hints on agent cards must be finite, and one bad hint must not scramble reviewer ranking."""

import json
import math

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard
from agentsmessenger.router import RouterConfig, known_cost
from agentsmessenger.server import OnboardBody

BAD = [float("inf"), float("-inf"), float("nan"), -1.0]


def make_bus():
    return Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))


@pytest.mark.parametrize("field", ["cost_hint_usd", "eta_hint_s"])
@pytest.mark.parametrize("value", BAD)
def test_card_refuses_non_finite_or_negative_hints(field, value):
    with pytest.raises(ValidationError):
        AgentCard(name="a", **{field: value})


@pytest.mark.parametrize("field", ["cost_hint_usd", "eta_hint_s"])
def test_card_refuses_infinity_from_json(field):
    # FastAPI parses request bodies with json.loads, which accepts the Infinity and NaN literals.
    for literal in ("Infinity", "NaN"):
        with pytest.raises(ValidationError):
            AgentCard(**json.loads(f'{{"name": "a", "{field}": {literal}}}'))


def test_finite_hints_survive_registration():
    bus = make_bus()
    rec, _ = bus.register(AgentCard(name="a", capabilities=["verify"], cost_hint_usd=0.25, eta_hint_s=30))
    stored = {a.id: a for a in bus.store.list_agents()}[rec.id]
    assert (stored.cost_hint_usd, stored.eta_hint_s) == (0.25, 30)


@pytest.mark.parametrize("value", BAD)
def test_onboard_form_refuses_bad_cost(value):
    with pytest.raises(ValidationError):
        OnboardBody(name="a", kind="claude-code", skills=[], cost_hint_usd=value)


def test_known_cost():
    bus = make_bus()
    rec, _ = bus.register(AgentCard(name="a", capabilities=["verify"], cost_hint_usd=0.5))
    assert known_cost(rec) == 0.5
    assert known_cost(rec.model_copy(update={"cost_hint_usd": None})) is None
    for value in BAD:
        assert known_cost(rec.model_copy(update={"cost_hint_usd": value})) is None


@pytest.mark.parametrize("value", [float("inf"), float("nan")])
def test_one_non_finite_cost_does_not_scramble_ranking(value):
    bus = make_bus()
    pricey, _ = bus.register(AgentCard(name="alpha-pricey", capabilities=["verify"], cost_hint_usd=0.5))
    cheap, _ = bus.register(AgentCard(name="zeta-cheap", capabilities=["verify"], cost_hint_usd=0.01))
    odd, _ = bus.register(AgentCard(name="mid-odd", capabilities=["verify"], cost_hint_usd=0.1))
    # A record built in memory skips validation, as one from an older card or another code path could.
    odd = odd.model_copy(update={"cost_hint_usd": value})
    ranked = bus.score_candidates([(pricey, "verify", True), (cheap, "verify", True), (odd, "verify", True)])
    assert all(math.isfinite(c["score"]) for c in ranked)
    names = [c["name"] for c in ranked]
    assert names.index("zeta-cheap") < names.index("alpha-pricey")  # the cheaper reviewer still wins on cost
    assert {c["name"]: c["cost_hint_usd"] for c in ranked}["mid-odd"] is None  # shown as unknown, and JSON-safe


def test_non_finite_cost_counts_as_unknown_under_a_budget():
    bus = make_bus()
    rec, _ = bus.register(AgentCard(name="a", capabilities=["verify"]))
    odd = rec.model_copy(update={"cost_hint_usd": float("inf")})
    ranked = bus.score_candidates([(odd, "verify", True)], budget_left=1.0)
    assert [c["name"] for c in ranked] == ["a"]  # unknown cost is ranked as unknown, like a card with no hint
