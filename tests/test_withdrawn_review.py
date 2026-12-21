"""A review is withdrawn when the work leaves the agent whose result it checks.

If the worker releases or fails the thread, or the observer gives it to another agent, a verdict
the old reviewer sends afterwards must not close the thread, pay the old worker or count as its approval.
"""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def _under_review():
    """A priced request whose worker posted a result that is now waiting for the reviewer."""
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    caller, _ = bus.register(AgentCard(name="caller", vendor="acme"))
    alpha, _ = bus.register(AgentCard(name="alpha", capabilities=["math.add"], vendor="openai", rates={"math.add": 0.02}))
    beta, _ = bus.register(AgentCard(name="beta", capabilities=["math.add"], vendor="openai", rates={"math.add": 0.03}))
    rev, _ = bus.register(AgentCard(name="rev", capabilities=["verify"], vendor="anthropic"))
    req = bus.send(caller, EnvelopeIn(to=Address(capability="math.add"), intent=Intent.request, payload={"a": 2, "b": 3},
                                      text="add these"))
    tid = req.thread_id
    worker, other = (alpha, beta) if bus.get_thread(tid).assigned_to == alpha.id else (beta, alpha)
    bus.claim(worker, tid)
    bus.set_state(worker, tid, ThreadState.working)
    bus.send(worker, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"sum": 6}, text="6", in_reply_to=req.seq))
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["verifier"] == rev.id
    return bus, worker, other, rev, tid


def _late_approval(bus, rev, tid, review_seq):
    bus.send(rev, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=review_seq,
                             payload={"verdict": "approve", "notes": "checked", "issues": []}, text="Approved: checked"))
    return bus.get_thread(tid)


def _nothing_paid_or_credited(bus, t, worker):
    assert t.state == ThreadState.open
    assert t.owner is None
    assert not t.routing.get("paid")
    assert bus.store.stats(worker.id)["approved"] == 0
    assert not bus.store.ledger(worker.id) and bus.store.balance(worker.id) == 0


def test_release_withdraws_the_review_and_a_late_approval_does_nothing():
    bus, worker, _, rev, tid = _under_review()
    review_seq = bus.get_thread(tid).verification["request_seq"]
    t = bus.set_state(worker, tid, ThreadState.open, "can't finish this")
    assert t.verification["status"] == "withdrawn"
    assert "released" in t.verification["withdrawn_reason"]
    t = _late_approval(bus, rev, tid, review_seq)
    _nothing_paid_or_credited(bus, t, worker)
    assert t.verification["status"] == "withdrawn"  # the verdict isn't work either: the reviewer didn't become the owner


def test_failure_hands_work_on_and_the_old_review_cannot_close_or_pay():
    bus, worker, other, rev, tid = _under_review()
    review_seq = bus.get_thread(tid).verification["request_seq"]
    t = bus.set_state(worker, tid, ThreadState.failed, "my sum was wrong")
    assert t.state == ThreadState.open and t.assigned_to == other.id
    assert t.verification["status"] == "withdrawn"
    t = _late_approval(bus, rev, tid, review_seq)
    _nothing_paid_or_credited(bus, t, worker)
    # The next agent's work is reviewed on its own, and only its approval pays, at its price.
    req_seq = t.routing["request_seq"]
    bus.claim(other, tid)
    bus.set_state(other, tid, ThreadState.working)
    bus.send(other, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"sum": 5}, text="5", in_reply_to=req_seq))
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["status"] == "pending"
    assert t.verification["worker"] == other.id and t.verification["request_seq"] != review_seq
    t = _late_approval(bus, rev, tid, t.verification["request_seq"])
    assert t.state == ThreadState.done
    assert t.routing["paid"] == (0.03 if other.name == "beta" else 0.02)
    assert bus.store.balance(other.id) == t.routing["paid"]
    assert bus.store.stats(other.id)["approved"] == 1
    assert bus.store.stats(worker.id)["approved"] == 0


def test_observer_reassign_withdraws_the_review():
    bus, worker, other, rev, tid = _under_review()
    review_seq = bus.get_thread(tid).verification["request_seq"]
    t = bus.assign(tid, other.name)
    assert t.assigned_to == other.id and t.verification["status"] == "withdrawn"
    t = _late_approval(bus, rev, tid, review_seq)
    _nothing_paid_or_credited(bus, t, worker)


def test_review_goes_on_while_the_same_worker_keeps_the_work():
    bus, worker, _, rev, tid = _under_review()
    review_seq = bus.get_thread(tid).verification["request_seq"]
    t = bus.set_state(worker, tid, ThreadState.working)
    assert t.verification["status"] == "pending"
    t = _late_approval(bus, rev, tid, review_seq)
    assert t.state == ThreadState.done
    assert t.routing["paid"] == (0.02 if worker.name == "alpha" else 0.03)
    assert bus.store.stats(worker.id)["approved"] == 1
