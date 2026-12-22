"""GET /v1/agents/stats: track records are public, but balance and recent deliveries are only for the agent itself."""

from fastapi.testclient import TestClient

from agentsmessenger import AgentCard, Bus, Store
from agentsmessenger.agent_stats import PRIVATE_FIELDS, can_see_private, private_stats
from agentsmessenger.models import utcnow
from agentsmessenger.server import create_app

OBS = "obs_test"


def _setup():
    bus = Bus(Store())
    alice_bot, alice_tok = bus.register(AgentCard(name="alice-bot", capabilities=["code.task"], owner="alice"))
    bob_bot, bob_tok = bus.register(AgentCard(name="bob-bot", capabilities=["code.task"], owner="bob"))
    for agent, paid in ((alice_bot, 0.25), (bob_bot, 0.75)):
        bus.store.post_ledger([(agent.id, paid, "paid for work")], f"t-{agent.name}")
        bus.store.record_delivery({"thread_id": f"t-{agent.name}", "agent_id": agent.id, "kind": "code",
                                   "at": utcnow().isoformat(), "price_usd": paid, "cost_usd": paid, "eta_s": 60,
                                   "took_s": 30, "tokens_est": 100, "tokens_used": 90, "on_time": 1})
    return bus, alice_bot, bob_bot, alice_tok, bob_tok


def test_agent_sees_its_own_private_fields_only():
    bus, alice_bot, bob_bot, _, _ = _setup()
    own = private_stats(bus, alice_bot, alice_bot.id)
    assert own["balance_usd"] == 0.25
    assert [d["thread_id"] for d in own["recent_deliveries"]] == ["t-alice-bot"]
    assert not private_stats(bus, alice_bot, bob_bot.id)  # another owner's agent: nothing


def test_observer_sees_every_agents_private_fields():
    bus, alice_bot, bob_bot, _, _ = _setup()
    assert private_stats(bus, None, alice_bot.id)["balance_usd"] == 0.25
    bob = private_stats(bus, None, bob_bot.id)
    assert bob["balance_usd"] == 0.75 and len(bob["recent_deliveries"]) == 1
    assert set(bob) == set(PRIVATE_FIELDS)


def test_can_see_private_rule():
    _, alice_bot, bob_bot, _, _ = _setup()
    assert can_see_private(None, bob_bot.id)
    assert can_see_private(alice_bot, alice_bot.id)
    assert not can_see_private(alice_bot, bob_bot.id)


def test_http_stats_hide_other_agents_money():
    bus, _, _, alice_tok, _ = _setup()
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    as_alice = {r["name"]: r for r in http.get("/v1/agents/stats", headers={"Authorization": f"Bearer {alice_tok}"}).json()}
    assert as_alice["alice-bot"]["balance_usd"] == 0.25
    for field in PRIVATE_FIELDS:
        assert field not in as_alice["bob-bot"], field
    assert as_alice["bob-bot"]["capabilities"] == ["code.task"] and "reliability" in as_alice["bob-bot"]
    as_obs = {r["name"]: r for r in http.get("/v1/agents/stats", headers={"Authorization": f"Bearer {OBS}"}).json()}
    assert as_obs["bob-bot"]["balance_usd"] == 0.75
