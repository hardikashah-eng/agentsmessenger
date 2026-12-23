"""A human observer's own `ask_human` message must not change a thread's state.

`ask_human` means an agent pulls the human in. Sent by the human, it used to set
`waiting_human` unconditionally: that lifted a pause, cancelled a pending review and
blocked every agent on a question nobody had asked."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def make_thread(verify=False):
    bus = Bus(Store(), router=RouterConfig(verify=verify), market=MarketConfig(explore_rate=0, mode="instant"))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    req = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add"}))
    bus.claim(coder, req.thread_id)
    bus.set_state(coder, req.thread_id, ThreadState.working)
    return bus, user, coder, req.thread_id


def human(bus, tid, text, intent=Intent.ask_human):
    return bus.send(None, EnvelopeIn(thread_id=tid, intent=intent, text=text))


def test_human_ask_human_keeps_a_paused_thread_paused():
    bus, _, coder, tid = make_thread()
    bus.human_pause_thread(tid, True, "checking something")
    human(bus, tid, "why did you do that?")
    assert bus.get_thread(tid).state == ThreadState.paused
    # A plain follow-up from the human doesn't resume it either; only the resume control does.
    human(bus, tid, "ok, noted", intent=Intent.inform)
    t = bus.get_thread(tid)
    assert t.state == ThreadState.paused and t.pause_reason == "checking something"
    with pytest.raises(GuardError) as err:
        bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="still here"))
    assert err.value.code == "thread_paused"


def test_human_ask_human_does_not_block_agents_on_a_working_thread():
    bus, _, coder, tid = make_thread()
    human(bus, tid, "quick question for the team")
    assert bus.get_thread(tid).state == ThreadState.working
    sent = bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="answering"))
    assert sent.thread_id == tid and bus.get_thread(tid).state == ThreadState.working


def test_human_ask_human_keeps_a_human_review_pending():
    bus, _, coder, tid = make_thread(verify=True)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "a + b"}))
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["verifier"] == "human"
    human(bus, tid, "is this tested?")
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["status"] == "pending"


def test_human_ask_human_starting_a_thread_leaves_it_open():
    bus, _, _, _ = make_thread()
    env = bus.send(None, EnvelopeIn(intent=Intent.ask_human, to=Address(capability="code.task"), text="anyone?"))
    assert bus.get_thread(env.thread_id).state == ThreadState.open


def test_agent_ask_human_still_waits_and_a_human_reply_resumes():
    bus, _, coder, tid = make_thread()
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="ship it?"))
    assert bus.get_thread(tid).state == ThreadState.waiting_human
    # The human's own ask_human changes nothing here either; their reply resumes the work.
    human(bus, tid, "which version?")
    assert bus.get_thread(tid).state == ThreadState.waiting_human
    human(bus, tid, "yes, ship it", intent=Intent.inform)
    assert bus.get_thread(tid).state == ThreadState.working
