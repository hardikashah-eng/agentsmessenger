"""A waiting sign-off belongs to one result: a newer result or a later review supersedes it.

The owner is asked to sign off on result #N after a reviewer agent approves it. If the worker then
posts a newer result, and that result is rejected or approved without a hold, the old request must
not stay "waiting": it would block switching sign-off off for the task and could be signed for the
wrong result.
"""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def _waiting_for_signoff():
    """A code task whose first result a reviewer approved, now held for the owner's sign-off."""
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    caller, _ = bus.register(AgentCard(name="caller", vendor="acme"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], vendor="openai"))
    rev, _ = bus.register(AgentCard(name="rev", capabilities=["code.review", "verify"], vendor="anthropic"))
    bus.set_signoff_kinds(["*"])
    req = bus.send(caller, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request,
                                      payload={"task": "add(a, b)"}, text="write add"))
    tid = req.thread_id
    bus.claim(coder, tid)
    bus.set_state(coder, tid, ThreadState.working)
    _result(bus, coder, tid, req.seq, "def add(a, b): return a + b")
    _verdict(bus, rev, tid, "approve")
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["signoff"]["state"] == "waiting"
    return bus, coder, rev, tid, req.seq


def _result(bus, coder, tid, req_seq, code):
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": code}, text=code, in_reply_to=req_seq))


def _verdict(bus, rev, tid, verdict):
    review_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(rev, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=review_seq,
                             payload={"verdict": verdict, "notes": "checked", "issues": []}, text=f"{verdict}: checked"))
    return bus.get_thread(tid)


def test_a_newer_result_lets_the_owner_switch_signoff_off_again():
    bus, coder, rev, tid, req_seq = _waiting_for_signoff()
    first = bus.get_thread(tid).verification["signoff"]["result_seq"]
    _result(bus, coder, tid, req_seq, "def add(a, b): return b + a")
    t = bus.get_thread(tid)
    assert t.verification["verifier"] == rev.id and t.verification["result_seq"] != first
    t = bus.require_signoff(tid, False)  # the old request no longer waits on anyone
    assert t.verification["signoff_required"] is False


def test_a_rejected_newer_result_does_not_leave_the_old_signoff_waiting():
    bus, coder, rev, tid, req_seq = _waiting_for_signoff()
    _result(bus, coder, tid, req_seq, "def add(a, b): return a - b")
    t = _verdict(bus, rev, tid, "reject")
    assert t.state == ThreadState.working
    assert t.verification["signoff"]["state"] == "superseded"
    t = bus.require_signoff(tid, False)
    assert t.verification["signoff_required"] is False


def test_an_approved_newer_result_without_a_hold_closes_and_retires_the_old_request():
    bus, coder, rev, tid, req_seq = _waiting_for_signoff()
    bus.set_signoff_kinds([])  # the owner stopped asking for sign-off meanwhile
    _result(bus, coder, tid, req_seq, "def add(a, b): return b + a")
    t = _verdict(bus, rev, tid, "approve")
    assert t.state == ThreadState.done
    assert t.verification["signoff"]["state"] == "superseded"


def test_an_approved_newer_result_asks_again_for_the_newer_result():
    bus, coder, rev, tid, req_seq = _waiting_for_signoff()
    _result(bus, coder, tid, req_seq, "def add(a, b): return b + a")
    t = _verdict(bus, rev, tid, "approve")
    assert t.state == ThreadState.verifying and t.verification["signoff"]["state"] == "waiting"
    assert t.verification["signoff"]["result_seq"] == t.verification["result_seq"]


def test_a_waiting_signoff_still_blocks_switching_off_and_is_signed_by_the_owner():
    bus, _, _, tid, _ = _waiting_for_signoff()
    with pytest.raises(GuardError) as err:
        bus.require_signoff(tid, False)
    assert err.value.code == "signoff_waiting"
    t = bus.human_verdict(tid, "approve")
    assert t.state == ThreadState.done and t.verification["signoff"]["state"] == "signed"
    assert not t.verification.get("overridden_by_human")


def test_the_owner_deciding_during_the_newer_review_does_not_sign_the_old_result():
    bus, coder, _, tid, req_seq = _waiting_for_signoff()
    _result(bus, coder, tid, req_seq, "def add(a, b): return b + a")
    t = bus.human_verdict(tid, "approve")
    assert t.state == ThreadState.done and t.verification["overridden_by_human"] is True
    assert t.verification["signoff"]["state"] == "superseded"
    assert t.verification["signoff"]["superseded_by"] == t.verification["result_seq"]
