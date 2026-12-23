"""Spend totals read to the micro-dollar: running float sums must not leak drift like 0.30000000000000004."""

from agentsmessenger import Bus, Store
from agentsmessenger.caps import cost_day
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


def test_store_stats_cost_is_read_to_the_micro_dollar():
    store = Store()
    agent, _ = store.register_agent(AgentCard(name="coder"))
    for cost in (0.1, 0.2):
        store.bump_stats(agent.id, cost_usd=cost)
    assert repr(store.stats(agent.id)["cost_usd"]) == "0.3"


def test_store_daily_spend_is_read_to_the_micro_dollar():
    store = Store()
    agent, _ = store.register_agent(AgentCard(name="coder"))
    for cost in (0.1, 0.2):
        store.add_spend(agent.id, "2026-12-24", cost)
    assert repr(store.spent_on(agent.id, "2026-12-24")) == "0.3"
    assert repr(store.spent_on("*", "2026-12-24")) == "0.3"
    assert store.spent_on(agent.id, "2026-12-25") == 0.0


def test_stats_without_spend_keep_counters_and_read_zero_cost():
    store = Store()
    agent, _ = store.register_agent(AgentCard(name="idle"))
    st = store.stats(agent.id)
    assert st["cost_usd"] == 0.0 and st["approved"] == 0
    store.bump_stats(agent.id, approved=1)
    assert store.stats(agent.id)["approved"] == 1 and isinstance(store.stats(agent.id)["approved"], int)


def test_agent_track_record_matches_the_thread_total_after_several_sends():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add(a, b)"})).thread_id
    bus.claim(coder, tid)
    for cost in (0.1, 0.2):
        bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.inform, payload={"step": cost}, cost_usd=cost))
    thread = bus.store.get_thread(tid)
    assert thread.spent_usd == 0.3
    # The same spend, as /v1/agents/stats and the cost caps read it.
    assert bus.store.stats(coder.id)["cost_usd"] == thread.spent_usd
    assert bus.store.spent_on(coder.id, cost_day()) == thread.spent_usd
