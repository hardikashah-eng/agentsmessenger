"""An agent's ETA hint is bounded: a huge one is refused, and one already saved can't strand a request."""

from datetime import datetime, timezone

import pytest

from agentsmessenger import AgentCard, Bus, EnvelopeIn, Intent, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import MAX_ETA_S, Address, bounded_eta_s
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import ScheduleIn, Scheduler

HUGE = 3e11  # finite, but `now + timedelta(seconds=HUGE)` is past the year 9999


def make_bus(mode="instant"):
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode=mode))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def saved_with_huge_eta(bus, name="slow", caps=("code.task",)):
    """An agent whose card was saved before the bound: written straight to the store, past the bus's check."""
    a, _ = bus.register(AgentCard(name=name, capabilities=list(caps)))
    return bus.store.update_card(a.id, AgentCard(name=name, capabilities=list(caps), eta_hint_s=HUGE))


def ask(bus, user, cap="code.task"):
    return bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability=cap), payload={"task": "add tests"}))


@pytest.mark.parametrize("eta", [HUGE, MAX_ETA_S + 1])  # infinity and NaN: see test_bounded_eta_s
def test_register_and_update_refuse_an_eta_hint_past_a_year(eta):
    bus, user = make_bus()
    with pytest.raises(GuardError) as e:
        bus.register(AgentCard(name="slow", capabilities=["code.task"], eta_hint_s=eta))
    assert e.value.status == 422 and e.value.code == "bad_eta_hint"
    with pytest.raises(GuardError):
        bus.update_card(user, AgentCard(name="user", eta_hint_s=eta))
    assert bus.store.get_agent("slow") is None and bus.store.get_agent("user").eta_hint_s is None


def test_an_eta_hint_up_to_a_year_is_kept():
    bus, user = make_bus()
    a, _ = bus.register(AgentCard(name="slow", capabilities=["code.task"], eta_hint_s=MAX_ETA_S))
    t = bus.get_thread(ask(bus, user).thread_id)
    assert t.assigned_to == a.id and t.routing["eta_s"] == MAX_ETA_S and t.routing["due_at"]


def test_a_saved_huge_eta_hint_no_longer_strands_the_request():
    bus, user = make_bus()
    slow = saved_with_huge_eta(bus)
    assert slow.eta_hint_s == HUGE  # older rows still load
    stored = ask(bus, user)  # raised OverflowError after storing the request, leaving the thread unrouted
    t = bus.get_thread(stored.thread_id)
    assert t.assigned_to == slow.id
    assert t.routing["eta_s"] is None and t.routing["due_at"] is None  # treated as unknown
    assert [d for d in bus.inbox(slow) if d.envelope.seq == stored.seq]
    routed = [m.text for m in bus.store.thread_messages(t.id) if m.payload.get("event") == "routed"]
    assert routed and "ETA" not in routed[0]


def test_a_saved_huge_eta_hint_no_longer_fakes_a_sent_schedule_run():
    bus, _ = make_bus()
    slow = saved_with_huge_eta(bus, caps=("text.write", "summarize"))
    clock = {"now": datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)}
    sched = Scheduler(bus, clock=lambda: clock["now"])
    s = sched.create(ScheduleIn(task="Summarize my inbox", when="every day at 16", tz="UTC"))
    clock["now"] = datetime(2026, 12, 14, 16, 0, 5, tzinfo=timezone.utc)
    assert sched.tick() == [s.id]
    s = sched.get(s.id)
    assert s.last_status == "sent" and bus.get_thread(s.last_thread_id).assigned_to == slow.id


def test_an_awarded_bid_past_a_year_counts_as_unknown():
    bus, user = make_bus(mode="auction")
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    tid = ask(bus, user).thread_id
    bus.submit_bid(coder, tid, 0.02, eta_s=2 * MAX_ETA_S)  # the only invited bidder: closes at once
    t = bus.get_thread(tid)
    assert t.assigned_to == coder.id and t.routing["eta_s"] is None and t.routing["due_at"] is None


@pytest.mark.parametrize("eta,expected", [(120, 120), (0, 0), (MAX_ETA_S, MAX_ETA_S), (MAX_ETA_S + 1, None),
                                          (HUGE, None), (float("inf"), None), (float("nan"), None), (-1, None),
                                          (True, None), ("60", None), (None, None)])
def test_bounded_eta_s(eta, expected):
    assert bounded_eta_s(eta) == expected
