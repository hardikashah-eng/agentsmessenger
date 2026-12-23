"""Bid calls and over-budget refusals name the budget a bid is checked against: what is left, not the full budget."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent


@pytest.fixture
def market():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coders = [bus.register(AgentCard(name=f"coder-{i}", capabilities=["code.task"]))[0] for i in range(3)]
    return bus, user, coders


def _auction(bus, user, budget_usd=None, cost_usd=0.0):
    env = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request, payload={"x": 1},
                                    bidding="auction", budget_usd=budget_usd, cost_usd=cost_usd))
    assert bus.get_thread(env.thread_id).market["status"] == "open"
    return env.thread_id


def _bid_calls(bus, tid):
    return [m.payload for m in bus.store.thread_messages(tid, 0, 100) if m.payload.get("kind") == "bid_call"]


def test_bid_call_shows_the_budget_left_after_the_request_cost(market):
    bus, user, _ = market
    tid = _auction(bus, user, budget_usd=5.0, cost_usd=1.0)
    calls = _bid_calls(bus, tid)
    assert len(calls) == 3
    assert all(c["budget_usd"] == 5.0 and c["budget_left_usd"] == 4.0 for c in calls)


def test_refusal_names_the_budget_left_and_a_bid_of_exactly_that_is_taken(market):
    bus, user, coders = market
    tid = _auction(bus, user, budget_usd=5.0, cost_usd=1.0)
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coders[0], tid, 4.5, eta_s=60)
    assert e.value.status == 422 and e.value.code == "over_budget"
    assert "$4.00" in str(e.value) and "$5.00" in str(e.value)
    assert not bus.get_thread(tid).market["bids"]
    assert bus.submit_bid(coders[0], tid, 4.0, eta_s=60)["accepted"]


def test_sub_cent_budget_left_is_shown_exactly(market):
    bus, user, coders = market
    tid = _auction(bus, user, budget_usd=0.05, cost_usd=0.0442)
    assert _bid_calls(bus, tid)[0]["budget_left_usd"] == 0.0058
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coders[0], tid, 0.006)
    assert "$0.0058" in str(e.value)


def test_nothing_spent_and_no_budget_keep_their_meaning(market):
    bus, user, coders = market
    tid = _auction(bus, user, budget_usd=0.05)
    assert _bid_calls(bus, tid)[0]["budget_left_usd"] == 0.05
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coders[0], tid, 0.06)
    assert e.value.code == "over_budget" and "$0.05" in str(e.value)

    bus.guards.config.default_thread_budget_usd = None
    tid = _auction(bus, user)
    assert bus.get_thread(tid).budget_usd is None
    assert _bid_calls(bus, tid)[0]["budget_left_usd"] is None
    assert bus.submit_bid(coders[0], tid, 100.0)["accepted"]
