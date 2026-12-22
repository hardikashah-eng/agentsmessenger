"""A paused thread stays paused until the observer resumes it, and a paused agent can't change thread states.

Agents can't send on a paused thread (guards.check_send), but set_state let the thread's owner or creator
move it straight back to 'working', 'open' or 'failed', which undid the loop guard's pause or the observer's
own. A paused agent could likewise still close, fail or release threads while its sends were refused."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"),
              guard_config=GuardConfig(loop_repeat_threshold=3))
    user, _ = bus.register(AgentCard(name="user"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["code.task"]))
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add(a, b)"})).thread_id
    bus.claim(worker, tid)
    bus.set_state(worker, tid, ThreadState.working)
    return bus, user, worker, tid


@pytest.mark.parametrize("target", [ThreadState.working, ThreadState.open, ThreadState.failed, ThreadState.done])
def test_owner_cannot_lift_the_observers_pause(target):
    bus, _, worker, tid = make_bus()
    bus.human_pause_thread(tid, True, "checking the spend")
    with pytest.raises(GuardError) as e:
        bus.set_state(worker, tid, target)
    assert e.value.code == "thread_paused" and e.value.status == 423
    t = bus.get_thread(tid)
    assert t.state == ThreadState.paused and t.pause_reason == "checking the spend" and t.owner == worker.id


def test_creator_cannot_lift_the_observers_pause():
    bus, user, _, tid = make_bus()
    bus.human_pause_thread(tid, True)
    with pytest.raises(GuardError) as e:
        bus.set_state(user, tid, ThreadState.open)
    assert e.value.code == "thread_paused"
    assert bus.get_thread(tid).state == ThreadState.paused


def test_asker_may_still_withdraw_a_paused_request():
    bus, user, worker, tid = make_bus()
    bus.human_pause_thread(tid, True)
    t = bus.set_state(user, tid, ThreadState.failed, "canceled via A2A")
    assert t.state == ThreadState.failed and t.owner == worker.id  # ended, not rerouted to another agent


def test_looping_agent_cannot_resume_the_loop_guards_pause():
    bus, _, worker, tid = make_bus()
    with pytest.raises(GuardError):
        for _ in range(6):
            bus.send(worker, EnvelopeIn(thread_id=tid, intent=Intent.inform, payload={"same": True}, text="still working"))
    assert bus.get_thread(tid).state == ThreadState.paused
    with pytest.raises(GuardError) as e:
        bus.set_state(worker, tid, ThreadState.working)
    assert e.value.code == "thread_paused"
    with pytest.raises(GuardError):  # so it still can't post again
        bus.send(worker, EnvelopeIn(thread_id=tid, intent=Intent.inform, payload={"same": True}, text="still working"))


def test_observer_still_resumes_and_closes_a_paused_thread():
    bus, _, worker, tid = make_bus()
    bus.human_pause_thread(tid, True)
    assert bus.human_pause_thread(tid, False).state == ThreadState.working
    bus.human_pause_thread(tid, True)
    assert bus.set_state(None, tid, ThreadState.failed, "stopped by observer").state == ThreadState.failed
    assert bus.get_thread(tid).owner == worker.id


def test_paused_agent_cannot_change_thread_state():
    bus, _, worker, tid = make_bus()
    bus.human_pause_agent(worker.id, True)
    paused = bus.store.get_agent(worker.id)
    for target in (ThreadState.done, ThreadState.failed, ThreadState.open):
        with pytest.raises(GuardError) as e:
            bus.set_state(paused, tid, target)
        assert e.value.code == "agent_paused" and e.value.status == 423
    assert bus.get_thread(tid).state == ThreadState.working
    bus.human_pause_agent(worker.id, False)
    assert bus.set_state(bus.store.get_agent(worker.id), tid, ThreadState.done).state == ThreadState.done
