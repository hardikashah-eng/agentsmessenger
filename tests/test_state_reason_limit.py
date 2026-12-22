"""A long reason on a state change can't break the change halfway (bus level, no HTTP)."""

from agentsmessenger import Bus, Store
from agentsmessenger.bus import REASON_CHARS
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig

LONG = "x" * 19_990  # under EnvelopeIn.text's 20,000 limit, but not once the router quotes it


def setup_routed(names=("writer-a", "writer-b")):
    bus = Bus(Store(), router=RouterConfig(verify=False))
    for name in names:
        bus.register(AgentCard(name=name, capabilities=["text.write"]))
    env = bus.send(None, EnvelopeIn(intent=Intent.request, text="write a haiku about tea", payload={"task": "write a haiku"}))
    t = bus.get_thread(env.thread_id)
    worker = bus.store.get_agent(t.assigned_to)
    bus.claim(worker, t.id)
    return bus, t.id, worker


def work_copies_for(bus, thread_id, agent_id):
    return [m for m in bus.store.thread_messages(thread_id, 0, 1000)
            if m.intent == Intent.request and m.sender == "system" and m.to.agent == agent_id]


def test_failure_with_long_reason_still_sends_the_work_to_the_next_agent():
    bus, tid, worker = setup_routed()
    bus.set_state(worker, tid, ThreadState.failed, LONG)
    t = bus.get_thread(tid)
    assert t.state == ThreadState.open
    assert t.assigned_to and t.assigned_to != worker.id
    assert len(work_copies_for(bus, tid, t.assigned_to)) == 1  # main: none, so the next agent timed out on work it never got
    assert len(t.routing["last_reason"]) <= REASON_CHARS + 40
    events = [m.payload.get("event") for m in bus.store.thread_messages(tid, 0, 1000)]
    assert "rerouted" in events
    packet = bus.handoff_packet(t, t.assigned_to)
    assert len(packet["from"]["reason"]) <= REASON_CHARS + 40


def test_failure_with_long_reason_and_nobody_left_records_the_failure():
    bus, tid, worker = setup_routed(("writer-a",))
    bus.set_state(worker, tid, ThreadState.failed, LONG)
    t = bus.get_thread(tid)
    assert t.state == ThreadState.failed
    msgs = bus.store.thread_messages(tid, 0, 1000)
    assert msgs[-1].payload.get("event") == "state"
    assert len(msgs[-1].text) < 1000


def test_other_state_changes_record_their_event_with_a_long_reason():
    bus, tid, worker = setup_routed()
    bus.set_state(worker, tid, ThreadState.working, LONG)
    msgs = bus.store.thread_messages(tid, 0, 1000)
    assert bus.get_thread(tid).state == ThreadState.working
    assert msgs[-1].payload.get("event") == "state"
    assert msgs[-1].payload["reason"].endswith("…")
    assert len(msgs[-1].payload["reason"]) == REASON_CHARS


def test_observer_pause_reason_is_clipped_and_short_reasons_are_kept():
    bus, tid, worker = setup_routed()
    bus.set_state(worker, tid, ThreadState.working, "picking it up")
    assert bus.store.thread_messages(tid, 0, 1000)[-1].payload["reason"] == "picking it up"
    t = bus.human_pause_thread(tid, True, LONG)
    assert t.state == ThreadState.paused
    assert len(t.pause_reason) == REASON_CHARS
