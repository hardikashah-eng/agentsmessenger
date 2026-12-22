"""A reviewer's plain-text verdict: clean-bill phrases approve, explicit markers decide, the rest goes to a human."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn
from agentsmessenger.router import RouterConfig, verdict_from_text


def _bus_with_result(*, reviewer: bool):
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], vendor="openai"))
    checker = None
    if reviewer:
        checker, _ = bus.register(AgentCard(name="reviewer", capabilities=["code.review"], vendor="anthropic"))
    req = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="code.task"),
                                    text="Write a python function add(a, b)"))
    bus.claim(coder, req.thread_id)
    bus.send(coder, EnvelopeIn(thread_id=req.thread_id, intent="result", payload={"code": "def add(a, b): return a + b"},
                               in_reply_to=req.seq))
    assert bus.get_thread(req.thread_id).state.value == "verifying"
    return bus, coder, checker, req.thread_id


@pytest.mark.parametrize("text", ["No issues found, looks good", "Changes look good", "Nothing to fix here."])
def test_reviewer_clean_bill_in_text_closes_the_thread(text):
    bus, coder, checker, tid = _bus_with_result(reviewer=True)
    request_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(checker, EnvelopeIn(thread_id=tid, intent="result", text=text, in_reply_to=request_seq))
    t = bus.get_thread(tid)
    assert t.state.value == "done"
    assert [h["verdict"] for h in t.verification["history"]] == ["approve"]
    assert bus.store.stats(coder.id)["approved"] == 1
    assert bus.store.stats(coder.id)["rejected"] == 0


def test_human_reviewer_clean_bill_closes_the_thread():
    bus, coder, _, tid = _bus_with_result(reviewer=False)
    assert bus.get_thread(tid).verification["verifier"] == "human"
    bus.send(None, EnvelopeIn(thread_id=tid, intent="result", text="No issues found, looks good"))
    t = bus.get_thread(tid)
    assert t.state.value == "done"
    assert bus.store.stats(coder.id)["rejected"] == 0


def test_reviewer_rejection_in_text_still_sends_work_back():
    bus, coder, checker, tid = _bus_with_result(reviewer=True)
    request_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(checker, EnvelopeIn(thread_id=tid, intent="result", text="Changes requested: add tests", in_reply_to=request_seq))
    t = bus.get_thread(tid)
    assert t.state.value == "working"
    assert bus.store.stats(coder.id)["rejected"] == 1


def test_structured_verdict_wins_over_text():
    bus, _, checker, tid = _bus_with_result(reviewer=True)
    request_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(checker, EnvelopeIn(thread_id=tid, intent="result", payload={"verdict": "reject", "notes": "wrong sign"},
                                 text="No issues found", in_reply_to=request_seq))
    assert bus.get_thread(tid).verification["history"][-1]["verdict"] == "reject"


@pytest.mark.parametrize("text, verdict", [
    ("APPROVE\nthe sum is right", "approve"),
    ("LGTM", "approve"),
    ("no major issues", "approve"),
    ("Looks good to me", "approve"),
    ("REJECT\nuses - instead of +", "reject"),
    ("No, this is wrong", "reject"),
    ("Not approved: missing tests", "reject"),
    ("fail", "reject"),
    ("No issues with style, but the logic is wrong", None),
    ("Looks good?", None),
    ("Okay, but the edge case fails", None),
    ("Notable problems: wrong sign", None),
    ("", None),
])
def test_verdict_from_text(text, verdict):
    assert verdict_from_text(text) == verdict
