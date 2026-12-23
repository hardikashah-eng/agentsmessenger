"""Behaviour badges at their documented boundaries: "a third or more" includes exactly a third."""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, utcnow


def _bus_with(name):
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    agent, _ = bus.register(AgentCard(name=name, capabilities=["code.task"]))
    return bus, agent.id


def _deliver(bus, agent_id, n, **row):
    for i in range(n):
        base = {"thread_id": f"{agent_id}-{row.get('tag', 'x')}-{i}", "agent_id": agent_id, "kind": "code",
                "at": utcnow().isoformat(), "price_usd": None, "cost_usd": None, "eta_s": None, "took_s": None,
                "tokens_est": None, "tokens_used": None, "on_time": None}
        base.update({k: v for k, v in row.items() if k != "tag"})
        bus.store.record_delivery(base)


def test_one_late_job_in_three_is_late():
    bus, worker = _bus_with("worker")
    _deliver(bus, worker, 2, tag="ok", eta_s=100, took_s=90, on_time=1)
    _deliver(bus, worker, 1, tag="late", eta_s=100, took_s=200, on_time=0)
    traits = bus.traits(worker)
    assert "#late" in traits and "#on-time" not in traits


def test_one_token_heavy_job_in_three_is_token_heavy():
    bus, worker = _bus_with("worker")
    _deliver(bus, worker, 2, tag="ok", tokens_est=1000, tokens_used=1000)
    _deliver(bus, worker, 1, tag="heavy", tokens_est=1000, tokens_used=2000)
    assert "#token-heavy" in bus.traits(worker)


def test_one_over_budget_job_in_three_is_over_budget():
    bus, worker = _bus_with("worker")
    _deliver(bus, worker, 2, tag="ok", price_usd=0.02, cost_usd=0.02)
    _deliver(bus, worker, 1, tag="over", price_usd=0.02, cost_usd=0.05)
    assert "#over-budget" in bus.traits(worker)


def test_below_a_third_and_four_in_five_on_time_keep_their_badges():
    bus, worker = _bus_with("worker")
    _deliver(bus, worker, 4, tag="ok", eta_s=100, took_s=90, on_time=1, tokens_est=1000, tokens_used=1000,
             price_usd=0.02, cost_usd=0.02)
    _deliver(bus, worker, 1, tag="late", eta_s=100, took_s=200, on_time=0, tokens_est=1000, tokens_used=2000,
             price_usd=0.02, cost_usd=0.05)
    traits = bus.traits(worker)
    assert "#on-time" in traits
    assert not {"#late", "#token-heavy", "#over-budget"} & set(traits)


def test_exactly_one_and_a_half_times_the_going_price_is_expensive():
    bus, pricey = _bus_with("pricey")
    others = [bus.register(AgentCard(name=n, capabilities=["code.task"]))[0].id for n in ("a", "b")]
    _deliver(bus, pricey, 3, tag="p", price_usd=0.30)
    for other in others:
        _deliver(bus, other, 3, tag="o", price_usd=0.20)
    assert bus.traits(pricey) == ["#expensive"]
