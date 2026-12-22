"""Workload suggestions never hand work to an agent that is itself stuck, and say plainly when the target already has work."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.workload import Workload


def two_stuck_coders(extra=()):
    """a-coder and b-coder each hold one task they haven't picked up; both are online."""
    bus = Bus(Store(), router=RouterConfig(claim_timeout_s=90), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    names = ["a-coder", "b-coder", *extra]
    agents = [bus.register(AgentCard(name=n, capabilities=["code.task"], cost_hint_usd=0.01 * (i + 1)))[0]
              for i, n in enumerate(names)]
    for a in (user, *agents):
        bus.store.touch(a.id)
    tids = []
    for who in ("a-coder", "b-coder"):
        tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                        payload={"task": f"job for {who}"})).thread_id
        if bus.get_thread(tid).assigned_to != bus.store.get_agent(who).id:
            bus.assign(tid, who)
        tids.append(tid)
    return bus, tids


def test_a_stuck_agent_is_not_suggested_as_the_free_one():
    bus, _ = two_stuck_coders()
    out = Workload(bus).summary(utcnow() + timedelta(seconds=120))
    status = {r["name"]: r["status"] for r in out["agents"]}
    assert status["a-coder"] == "Stuck" and status["b-coder"] == "Stuck"
    assert not out["suggestions"]  # neither coder has room: moving work between them helps nobody


def test_suggestions_go_to_the_agent_with_room_and_say_how_much_it_has():
    bus, tids = two_stuck_coders(extra=("c-coder",))
    out = Workload(bus).summary(utcnow() + timedelta(seconds=120))
    assert {r["name"]: r["status"] for r in out["agents"]}["c-coder"] == "Idle"
    assert [(s["thread_id"], s["from"], s["to"]) for s in out["suggestions"]] == [
        (tids[0], "a-coder", "c-coder"), (tids[1], "b-coder", "c-coder")]
    first, second = (s["why"] for s in out["suggestions"])
    assert "c-coder is free" in first
    assert "c-coder has room (1 open task)" in second and "is free" not in second
