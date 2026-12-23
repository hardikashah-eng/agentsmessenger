"""A state change the thread can't make (done after failed, failed after done) counts nothing: no approval,
no task, no pay, no failure, however often the owner retries it."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


@pytest.fixture
def env():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"], rates={"writing": 0.02}))
    sent = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"), text="Write a haiku"))
    tid = sent.thread_id
    assert bus.get_thread(tid).assigned_to == writer.id and bus.get_thread(tid).routing["price_usd"] == 0.02
    bus.claim(writer, tid)
    return bus, writer, tid


def track_record(bus, writer, tid):
    kind = bus.get_thread(tid).kind or "general"
    rep = bus.store.reputation(writer.id, kind, "worker")
    return {"stats": bus.store.stats(writer.id), "tasks": rep["tasks"], "failed": rep["failed"], "beta": rep["beta"],
            "earned": rep["earned_usd"], "balance": bus.store.balance(writer.id),
            "deliveries": len(bus.store.deliveries(writer.id))}


def refused(fn, *args):
    with pytest.raises(GuardError) as e:
        fn(*args)
    return e.value


def test_done_after_failed_counts_no_approval_or_pay(env):
    bus, writer, tid = env
    bus.set_state(writer, tid, ThreadState.failed, "can't do it")  # nobody else to take it: it fails
    assert bus.get_thread(tid).state == ThreadState.failed
    before = track_record(bus, writer, tid)
    for _ in range(3):
        err = refused(bus.set_state, writer, tid, ThreadState.done)
        assert "failed to done" in str(err)
    after = track_record(bus, writer, tid)
    assert after == before
    assert after["balance"] == 0 and after["tasks"] == 0 and after["stats"].get("approved", 0) == 0
    assert bus.get_thread(tid).routing.get("paid") is None


def test_failed_after_done_counts_no_failure(env):
    bus, writer, tid = env
    bus.send(writer, EnvelopeIn(intent=Intent.result, thread_id=tid, text="Leaves fall softly"))
    bus.set_state(writer, tid, ThreadState.done)
    assert bus.get_thread(tid).state == ThreadState.done
    before = track_record(bus, writer, tid)
    assert before["tasks"] == 1 and before["balance"] == pytest.approx(0.02)
    for _ in range(3):
        err = refused(bus.set_state, writer, tid, ThreadState.failed, "oops")
        assert "done to failed" in str(err)
    assert track_record(bus, writer, tid) == before
    assert bus.get_thread(tid).state == ThreadState.done
