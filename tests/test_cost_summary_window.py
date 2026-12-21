"""The spend summary counts each dollar once, on the day it was spent (bus level, no HTTP)."""

from datetime import datetime, timedelta, timezone

import pytest

from agentsmessenger import Bus, Store, store as store_module
from agentsmessenger.costs import cost_summary
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.planner import PlanIn, Planner
from agentsmessenger.router import RouterConfig

NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["research", "summarize", "text.write", "general"]))
    return bus, user, worker


def stamp(monkeypatch, when):
    """Messages and threads stored from now on carry this time."""
    monkeypatch.setattr(store_module, "utcnow", lambda: when)


def ask(bus, user, text="research agent protocols"):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="research"), payload={"task": text})
    return bus.send(user, env).thread_id


def spend(bus, worker, tid, cost, intent=Intent.inform):
    bus.send(worker, EnvelopeIn(thread_id=tid, intent=intent, payload={"text": "ok"}, cost_usd=cost))


def test_a_plan_is_not_counted_twice():
    bus, _, worker = make_bus()
    planner = Planner(bus)
    pid = planner.start(PlanIn(text="1. research topic one\n2. research topic two"))["thread_id"]
    for s in planner.view(pid)["steps"]:
        bus.claim(worker, s["thread_id"])
        spend(bus, worker, s["thread_id"], 0.10, Intent.result)
        bus.set_state(worker, s["thread_id"], ThreadState.done)
    planner.tick()
    assert bus.get_thread(pid).spent_usd == pytest.approx(0.20)  # the parent shows its steps' total
    s = cost_summary(bus.store, 7)
    assert s["total_usd"] == pytest.approx(0.20) and s["today_usd"] == pytest.approx(0.20)
    assert s["total_usd"] == pytest.approx(sum(r["cost_usd"] for r in s["by_agent"]))
    assert s["headline"].startswith("$0.20 on ")


def test_money_counts_on_the_day_it_was_spent(monkeypatch):
    bus, user, worker = make_bus()
    stamp(monkeypatch, NOW - timedelta(days=10))
    old = ask(bus, user)
    bus.claim(worker, old)
    spend(bus, worker, old, 0.05)  # spent 10 days ago: outside the week
    stamp(monkeypatch, NOW - timedelta(days=1))
    spend(bus, worker, old, 0.02)  # yesterday: in the week, not today
    stamp(monkeypatch, NOW - timedelta(hours=1))
    spend(bus, worker, old, 0.01)  # today, on a task opened 10 days ago
    s = cost_summary(bus.store, 7, now=NOW)
    assert s["tasks"] == 1 and s["total_usd"] == pytest.approx(0.03) and s["today_usd"] == pytest.approx(0.01)
    assert s["by_agent"] == [{"agent": "worker", "cost_usd": pytest.approx(0.03)}]
    assert s["by_kind"][0]["cost_usd"] == pytest.approx(0.03)
    assert cost_summary(bus.store, 30, now=NOW)["total_usd"] == pytest.approx(0.08)
    quiet = cost_summary(bus.store, 7, now=NOW + timedelta(days=10))
    assert quiet["tasks"] == 0 and quiet["total_usd"] == 0 and quiet["today_usd"] == 0


def test_today_starts_at_midnight_in_the_owners_time_zone(monkeypatch):
    monkeypatch.setenv("AMSG_TIMEZONE", "America/Los_Angeles")
    bus, user, worker = make_bus()
    stamp(monkeypatch, datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc))  # 10 PM on Dec 20 in Los Angeles
    tid = ask(bus, user)
    bus.claim(worker, tid)
    spend(bus, worker, tid, 0.04)
    stamp(monkeypatch, datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc))  # 10 AM on Dec 21 in Los Angeles
    spend(bus, worker, tid, 0.01)
    s = cost_summary(bus.store, 7, now=NOW)
    assert s["total_usd"] == pytest.approx(0.05) and s["today_usd"] == pytest.approx(0.01)
