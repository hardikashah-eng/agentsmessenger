"""With verification on, an owner's `done` that the thread can't take (failed, or held by the human) is refused
like any other bad move: no review starts, no review request goes out, and the thread keeps its state."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


@pytest.fixture
def env():
    bus = Bus(Store(), router=RouterConfig(verify=True), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    bus.register(AgentCard(name="checker", capabilities=["verify"]))
    sent = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"), text="Write a haiku"))
    tid = sent.thread_id
    bus.claim(writer, tid)
    return bus, writer, tid


def snapshot(bus, tid):
    t = bus.get_thread(tid)
    return {"state": t.state, "verification": dict(t.verification), "messages": t.message_count,
            "seqs": [m.seq for m in bus.store.thread_messages(tid, 0, 10_000)]}


def refused(bus, writer, tid):
    with pytest.raises(GuardError) as e:
        bus.set_state(writer, tid, ThreadState.done)
    return str(e.value)


def test_done_on_human_paused_thread_starts_no_review(env):
    bus, writer, tid = env
    bus.send(writer, EnvelopeIn(intent=Intent.result, thread_id=tid, text="Leaves fall softly"))
    assert bus.get_thread(tid).state == ThreadState.verifying
    bus.set_state(None, tid, ThreadState.paused, "hold on")
    before = snapshot(bus, tid)
    for _ in range(2):
        assert "paused" in refused(bus, writer, tid)  # a bad move here, or thread_paused once agents can't touch a paused thread
    assert snapshot(bus, tid) == before
    assert bus.get_thread(tid).pause_reason == "hold on"


@pytest.mark.parametrize("with_result", [True, False])
def test_done_on_failed_thread_is_refused(env, with_result):
    bus, writer, tid = env
    if with_result:
        bus.send(writer, EnvelopeIn(intent=Intent.result, thread_id=tid, text="Leaves fall softly"))
    bus.set_state(None, tid, ThreadState.failed, "not needed any more")
    before = snapshot(bus, tid)
    assert "failed to done" in refused(bus, writer, tid)
    assert snapshot(bus, tid) == before


def test_done_on_working_thread_still_goes_to_review(env):
    bus, writer, tid = env
    bus.set_state(writer, tid, ThreadState.working)
    with pytest.raises(GuardError) as e:
        bus.set_state(writer, tid, ThreadState.done)
    assert e.value.code == "result_required"  # an allowed move still asks for a result to review
    bus.send(writer, EnvelopeIn(intent=Intent.result, thread_id=tid, text="Leaves fall softly"))
    assert bus.set_state(writer, tid, ThreadState.done).state == ThreadState.verifying
