"""A human verdict rates an agent reviewer only on the result that reviewer actually judged."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, Address, EnvelopeIn, Intent, utcnow
from agentsmessenger.router import RouterConfig


def _setup():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], owner="alice", vendor="openai"))
    rev, _ = bus.register(AgentCard(name="rev", capabilities=["code.review"], owner="bob", vendor="anthropic"))
    for a in (user, coder, rev):
        bus.store.touch(a.id)
    first = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request,
                                      payload={"task": "add(a, b)"}))
    tid = first.thread_id
    bus.claim(coder, tid)
    return bus, tid, coder, rev


def _result(bus, coder, tid, code):
    return bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": code}))


def _verdict(bus, rev, tid, verdict, notes):
    t = bus.get_thread(tid)
    assert t.verification["status"] == "pending" and t.verification["verifier"] == rev.id
    bus.send(rev, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=t.verification["request_seq"],
                             payload={"verdict": verdict, "notes": notes}))


def _reviewer_rep(bus, rev):
    return bus.store.reputation(rev.id, "code", "reviewer")


def test_reviewer_is_not_rated_on_a_result_it_never_judged():
    bus, tid, coder, rev = _setup()
    _result(bus, coder, tid, "def add(a, b): return a - b")
    _verdict(bus, rev, tid, "reject", "subtracts instead of adding")  # a correct rejection of result 1
    assert bus.get_thread(tid).state.value == "working"
    _result(bus, coder, tid, "def add(a, b): return a + b")             # the fix, sent to rev again
    assert bus.get_thread(tid).verification["verifier"] == rev.id
    before = _reviewer_rep(bus, rev)

    # rev never answers about result 2; with no other reviewer, the human checks it and approves.
    bus.tick(utcnow() + timedelta(seconds=RouterConfig().verify_timeout_s + 5))
    t = bus.get_thread(tid)
    assert t.state.value == "verifying" and t.verification["verifier"] == "human"
    assert bus.human_verdict(tid, "approve").state.value == "done"

    # The human approved result 2; rev only ever judged result 1, and was right to reject it.
    after = _reviewer_rep(bus, rev)
    assert after["beta"] == before["beta"]
    assert after["alpha"] == before["alpha"]


def test_human_overruling_the_reviewer_on_the_same_result_still_counts():
    bus, tid, coder, rev = _setup()
    _result(bus, coder, tid, "def add(a, b): return a + b")
    _verdict(bus, rev, tid, "reject", "nope")
    _result(bus, coder, tid, "def add(a, b): return b + a")
    _verdict(bus, rev, tid, "reject", "still nope")  # second rejection: the human decides on this same result
    assert bus.get_thread(tid).state.value == "waiting_human"
    before = _reviewer_rep(bus, rev)
    assert bus.human_verdict(tid, "approve", "it's fine").state.value == "done"
    after = _reviewer_rep(bus, rev)
    assert after["beta"] > before["beta"]  # the human disagreed with rev's verdict on this result


def test_verdict_history_records_the_result_it_judged():
    bus, tid, coder, rev = _setup()
    first = _result(bus, coder, tid, "x = 1")
    _verdict(bus, rev, tid, "reject", "wrong")
    second = _result(bus, coder, tid, "x = 2")
    _verdict(bus, rev, tid, "approve", "right")
    history = bus.get_thread(tid).verification["history"]
    assert [h["result_seq"] for h in history] == [first.seq, second.seq]
