"""A finished (done or failed) thread's blackboard is a record: writes are refused, as for sends."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import Forbidden, GuardError
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def make_thread():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    user, _ = bus.register(AgentCard(name="user"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["code.task"]))
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(agent="worker"), payload={"task": "add"})).thread_id
    bus.claim(worker, tid)
    return bus, user, worker, tid


def finish(bus, worker, tid):
    bus.send(worker, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}))
    return bus.set_state(worker, tid, ThreadState.done)


def test_open_thread_blackboard_still_writes_and_deletes():
    bus, user, worker, tid = make_thread()
    assert bus.update_blackboard(worker, tid, {"verdict": "lgtm", "risk": 0.2}).blackboard == {"verdict": "lgtm", "risk": 0.2}
    assert bus.update_blackboard(user, tid, {"risk": None}).blackboard == {"verdict": "lgtm"}


def test_done_thread_refuses_blackboard_writes_like_sends():
    bus, user, worker, tid = make_thread()
    bus.update_blackboard(worker, tid, {"verdict": "lgtm"})
    assert finish(bus, worker, tid).state == ThreadState.done
    with pytest.raises(GuardError) as sent:
        bus.send(worker, EnvelopeIn(thread_id=tid, intent=Intent.inform, payload={"note": "late"}))
    for who, patch in ((worker, {"verdict": "rejected"}), (user, {"extra": "x"}), (worker, {"verdict": None})):
        with pytest.raises(GuardError) as wrote:
            bus.update_blackboard(who, tid, patch)
        assert wrote.value.code == sent.value.code == "thread_closed" and wrote.value.status == 409
    assert bus.get_thread(tid).blackboard == {"verdict": "lgtm"}


def test_failed_thread_refuses_blackboard_writes():
    bus, user, worker, tid = make_thread()
    bus.update_blackboard(user, tid, {"why": "no longer needed"})  # written while the thread is open
    assert bus.set_state(user, tid, ThreadState.failed, "canceled").state == ThreadState.failed
    with pytest.raises(GuardError) as wrote:
        bus.update_blackboard(worker, tid, {"why": None})
    assert wrote.value.code == "thread_closed" and "failed" in wrote.value.message
    assert bus.get_thread(tid).blackboard == {"why": "no longer needed"}


def test_non_participant_still_gets_forbidden_on_a_closed_thread():
    bus, _, worker, tid = make_thread()
    outsider, _ = bus.register(AgentCard(name="outsider"))
    finish(bus, worker, tid)
    with pytest.raises(Forbidden):
        bus.update_blackboard(outsider, tid, {"x": 1})
