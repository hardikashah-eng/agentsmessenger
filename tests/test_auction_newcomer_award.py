"""Auctions: when the award goes to a newcomer building a record, the thread says so and losers aren't told it was cheaper."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import AgentCard, Bus, EnvelopeIn, Store
from agentsmessenger.market import MarketConfig


@pytest.fixture
def auction():
    def make(explore_rate):
        bus = Bus(Store(), market=MarketConfig(explore_rate=explore_rate, auction_window_s=10))
        user, _ = bus.store.register_agent(AgentCard(name="user"))
        vet, _ = bus.store.register_agent(AgentCard(name="vet", capabilities=["code.task"], rates={"code.task": 0.01}))
        newbie, _ = bus.store.register_agent(AgentCard(name="newbie", capabilities=["code.task"], rates={"code.task": 0.05}))
        for _ in range(6):  # an established agent with a strong record: it has the best value
            bus.store.update_reputation(vet.id, "code", "worker", good=1.0, tasks=1, approved=1)
        tid = bus.send(user, EnvelopeIn(intent="request", to={"capability": "code.task"}, payload={"x": 1},
                                        bidding="auction")).thread_id
        bus.submit_bid(bus.store.get_agent(vet.id), tid, 0.01)
        bus.submit_bid(bus.store.get_agent(newbie.id), tid, 0.05)  # every invited agent bid: the auction closes
        events = {m.payload.get("event"): m for m in bus.store.thread_messages(tid)
                  if m.payload.get("event") in ("awarded", "not_awarded")}
        return bus.store.get_thread(tid), vet, newbie, events
    return make


def test_explored_newcomer_award_is_explained(auction):
    t, vet, newbie, events = auction(explore_rate=1.0)
    assert t.assigned_to == newbie.id and t.market["award_snapshot"]["ranked"][0]["explored"]

    lost = events["not_awarded"]
    assert lost.to.agent == vet.id
    assert "better value" not in lost.text  # the vet had the better value; it lost to the newcomer rule
    assert "newcomer" in lost.text and lost.payload["newcomer"] is True

    awarded = events["awarded"]
    assert "newcomer getting a chance to build a record" in awarded.text and awarded.payload["newcomer"] is True


def test_value_award_still_says_better_value(auction):
    t, vet, newbie, events = auction(explore_rate=0.0)
    assert t.assigned_to == vet.id

    lost = events["not_awarded"]
    assert lost.to.agent == newbie.id
    assert lost.text == "Not awarded: vet offered better value." and lost.payload["newcomer"] is False
    assert "newcomer" not in events["awarded"].text and events["awarded"].payload["newcomer"] is False
