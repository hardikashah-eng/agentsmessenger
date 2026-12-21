"""Resuming a paused thread, or answering an agent's question, puts the thread back where it was:
a pending review stays with its reviewer and an unanswered question stays on the owner's list."""

from datetime import timedelta

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import HUMAN, RouterConfig


def make_bus(reviewers=("rev1", "rev2")):
    bus = Bus(Store(), router=RouterConfig(verify=True), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], vendor="openai"))
    revs = [bus.register(AgentCard(name=n, capabilities=["code.review"], vendor=f"v{i}"))[0] for i, n in enumerate(reviewers)]
    return bus, user, coder, revs


def under_review(bus, user, coder):
    """A code task the coder finished; its result now waits for a reviewer."""
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add(a, b)"})).thread_id
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "def add(a, b): return a + b"}))
    assert bus.get_thread(tid).state == ThreadState.verifying
    return tid


def to_review(bus, reviewer):
    return [row["thread_id"] for row in bus.check_in(reviewer)["todo"]["to_review"]]


def test_resuming_a_paused_review_sends_it_back_to_its_reviewer():
    bus, user, coder, _ = make_bus()
    tid = under_review(bus, user, coder)
    t = bus.get_thread(tid)
    reviewer = bus.resolve_agent(t.verification["verifier"])
    t.verification["requested_at"] = (utcnow() - timedelta(minutes=10)).isoformat()  # asked long ago
    bus.store.save_thread(t)

    paused = bus.human_pause_thread(tid, True, "checking something")
    assert paused.state == ThreadState.paused and paused.paused_from == ThreadState.verifying
    assert not to_review(bus, reviewer)

    resumed = bus.human_pause_thread(tid, False)
    assert resumed.state == ThreadState.verifying and resumed.paused_from is None and resumed.pause_reason is None
    assert resumed.verification["status"] == "pending" and resumed.verification["verifier"] == reviewer.id
    assert to_review(bus, reviewer) == [tid]
    # The time spent paused doesn't count against the reviewer: no timeout on the next tick...
    assert not bus.tick(utcnow())
    # ...but the router still watches the review and moves it on if the reviewer stays silent.
    assert bus.tick(utcnow() + timedelta(seconds=301)) == [tid]

    verdict = EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=bus.get_thread(tid).verification["request_seq"],
                         payload={"verdict": "approve", "notes": "looks right"})
    bus.send(bus.resolve_agent(bus.get_thread(tid).verification["verifier"]), verdict)
    assert bus.get_thread(tid).state == ThreadState.done


def test_resuming_a_paused_human_review_keeps_it_waiting_for_the_owner():
    bus, user, coder, _ = make_bus(reviewers=())
    tid = under_review(bus, user, coder)
    assert bus.get_thread(tid).verification["verifier"] == HUMAN
    bus.human_pause_thread(tid, True)
    resumed = bus.human_pause_thread(tid, False)
    assert resumed.state == ThreadState.verifying and resumed.verification["status"] == "pending"
    assert [t.id for t in bus.store.threads_in_states(["verifying"])] == [tid]  # where the owner's list looks
    assert bus.human_verdict(tid, "approve").state == ThreadState.done


def test_resuming_keeps_an_unanswered_question_open():
    bus, user, coder, _ = make_bus()
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "x"})).thread_id
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Which Python version?"))
    bus.human_pause_thread(tid, True)
    assert bus.human_pause_thread(tid, False).state == ThreadState.waiting_human


def test_resuming_after_the_question_was_answered_goes_back_to_work():
    bus, user, coder, _ = make_bus()
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "x"})).thread_id
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Which Python version?"))
    bus.human_pause_thread(tid, True)
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="3.12"))  # answered while paused
    assert bus.get_thread(tid).state == ThreadState.paused
    assert bus.human_pause_thread(tid, False).state == ThreadState.working


def test_answering_a_question_asked_during_review_returns_to_the_review():
    bus, user, coder, _ = make_bus()
    tid = under_review(bus, user, coder)
    reviewer = bus.resolve_agent(bus.get_thread(tid).verification["verifier"])
    bus.send(reviewer, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Should negative numbers be allowed?"))
    assert bus.get_thread(tid).state == ThreadState.waiting_human
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="Yes, allow them."))
    t = bus.get_thread(tid)
    # The answer starts with "Yes" but is an answer, not a verdict: the review goes on with the same reviewer.
    assert t.state == ThreadState.verifying and t.verification["status"] == "pending"
    assert t.verification["verifier"] == reviewer.id and to_review(bus, reviewer) == [tid]


def test_answering_a_question_during_a_human_review_is_not_an_approval():
    bus, user, coder, _ = make_bus(reviewers=())
    tid = under_review(bus, user, coder)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Do you want docstrings too?"))
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="Yes please"))
    t = bus.get_thread(tid)
    assert t.state == ThreadState.verifying and t.verification["status"] == "pending" and t.verification["verifier"] == HUMAN


def test_resume_leaves_a_thread_that_is_not_paused_alone():
    bus, user, coder, _ = make_bus()
    tid = under_review(bus, user, coder)
    assert bus.human_pause_thread(tid, False).state == ThreadState.verifying
    before = len(bus.store.thread_messages(tid))
    assert bus.human_pause_thread(tid, False).state == ThreadState.verifying
    assert len(bus.store.thread_messages(tid)) == before  # no state-change note either

    bus.human_verdict(tid, "approve")
    with pytest.raises(GuardError) as e:
        bus.human_pause_thread(tid, False)
    assert e.value.code == "thread_closed"


def test_a_thread_paused_before_this_change_still_resumes_into_its_review():
    bus, user, coder, _ = make_bus()
    tid = under_review(bus, user, coder)
    t = bus.get_thread(tid)
    t.state, t.pause_reason, t.paused_from = ThreadState.paused, "old pause", None  # a row saved without paused_from
    bus.store.save_thread(t)
    assert bus.human_pause_thread(tid, False).state == ThreadState.verifying


def test_unclaimed_work_still_resumes_to_open():
    bus, user, _, _ = make_bus()
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "x"})).thread_id
    assert bus.get_thread(tid).state == ThreadState.open
    bus.human_pause_thread(tid, True)
    assert bus.human_pause_thread(tid, False).state == ThreadState.open
