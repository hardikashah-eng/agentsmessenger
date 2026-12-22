"""Sealed bids stay sealed after the award: a thread read by an agent shows no loser's price, ETA or tokens."""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


def _auction():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    agents = {n: bus.register(AgentCard(name=n, capabilities=["code.task"]))[0] for n in ("cheap-bad", "middle", "solid")}
    bus.store.update_reputation(agents["cheap-bad"].id, "code", "worker", good=1, bad=9, tasks=10)
    bus.store.update_reputation(agents["solid"].id, "code", "worker", good=9, tasks=9)
    request = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "parse dates"},
                         bidding="auction")
    tid = bus.send(user, request).thread_id
    bus.submit_bid(agents["cheap-bad"], tid, 0.01, eta_s=60, tokens_est=500)
    bus.submit_bid(agents["middle"], tid, 0.015, eta_s=300, tokens_est=4321)
    bus.submit_bid(agents["solid"], tid, 0.02, eta_s=90)  # the last invited bid closes it
    return bus, agents, tid


def test_losers_bid_is_not_readable_through_ranked_candidates():
    bus, agents, tid = _auction()
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == agents["solid"].id

    for reader in (agents["cheap-bad"].id, "outsider-agent-id"):
        seen = {c["name"]: c for c in bus.redact(t, reader).routing["candidates"]}
        middle = seen["middle"]
        assert middle["price_usd"] is None and middle["value_usd"] is None
        assert middle["eta_s"] is None and middle["credible_eta_s"] is None and middle["tokens_est"] is None
        assert "replay" not in middle  # replay.effective_cost was the sealed price
        assert "0.015" not in str(middle) and "4321" not in str(middle)
        assert seen["solid"]["price_usd"] == 0.02 and seen["solid"]["eta_s"] == 90  # the winning offer is public


def test_bidder_still_sees_own_offer_and_observer_sees_everything():
    bus, agents, tid = _auction()
    t = bus.get_thread(tid)
    mine = {c["name"]: c for c in bus.redact(t, agents["cheap-bad"].id).routing["candidates"]}["cheap-bad"]
    assert mine["price_usd"] == 0.01 and mine["tokens_est"] == 500 and mine["replay"]["effective_cost"] == 0.01

    full = {c["name"]: c for c in bus.redact(t, None).routing["candidates"]}["middle"]
    assert full["price_usd"] == 0.015 and full["replay"]["effective_cost"] == 0.015
    # The stored thread keeps every offer, so falling back to the next-best bid still works.
    assert {c["name"]: c for c in bus.get_thread(tid).routing["candidates"]}["middle"]["eta_s"] == 300
