"""Handoff packets carry the work so far, not reviewers' verdicts, and say when anything was trimmed."""

from agentsmessenger import Bus, Store
from agentsmessenger.handoff import HandoffBody
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


def make_bus():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))

    def agent(name, caps=(), cost=None):
        record, _ = bus.register(AgentCard(name=name, capabilities=list(caps), vendor="test", cost_hint_usd=cost))
        return record
    return bus, agent


def routed(bus, agent):
    return [d for d in bus.inbox(agent, 0, 500) if d.route]


def reply(bus, sender, env, intent, payload=None, **kw):
    return bus.send(sender, EnvelopeIn(thread_id=env.thread_id, in_reply_to=env.seq, intent=intent,
                                       payload=payload or {}, **kw))


def start(bus, user, worker):
    req = bus.send(user, EnvelopeIn(intent=Intent.request, subject="Research A2A libraries",
                                    text="Research the three best A2A libraries and compare them"))
    assert bus.get_thread(req.thread_id).assigned_to == worker.id
    work = routed(bus, worker)[-1].envelope
    bus.claim(worker, req.thread_id)
    return req.thread_id, work


def test_reviewer_verdicts_are_feedback_not_progress():
    bus, agent = make_bus()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    rev = agent("checker", ["verify"])
    tid, work = start(bus, user, a)
    reply(bus, a, work, Intent.inform, {"step": 1}, text="Found five candidate libraries")
    reply(bus, a, work, Intent.result, {"draft": "first draft"}, text="Draft comparison")
    review = routed(bus, rev)[-1].envelope
    assert bus.get_thread(tid).verification["request_seq"] == review.seq
    reply(bus, rev, review, Intent.result, {"verdict": "reject", "notes": "Cite sources"}, text="Rejected: Cite sources")
    assert bus.get_thread(tid).verification["status"] == "rejected"
    bus.hand_off(a, tid, HandoffBody(summary="Draft needs sources.", to="b-research"))
    packet = routed(bus, b)[-1].route["handoff"]
    # The reviewer's verdict reaches the next agent as feedback, once; it isn't a result of the work.
    assert packet["feedback"] == [{"by": "checker", "notes": "Cite sources"}]
    assert [s["by"] for s in packet["so_far"]] == ["a-research", "a-research"]
    assert [s["intent"] for s in packet["so_far"]] == ["inform", "result"]
    assert not packet["clipped"]


def test_trimmed_artifacts_mark_the_packet_clipped():
    bus, agent = make_bus()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid, work = start(bus, user, a)
    reply(bus, a, work, Intent.inform, text="Saved sources", artifacts=[f"https://example.com/s/{i:02d}" for i in range(25)])
    bus.hand_off(a, tid, HandoffBody(summary="Sources saved.", to="b-research"))
    packet = routed(bus, b)[-1].route["handoff"]
    assert len(packet["artifacts"]) == 20
    assert packet["clipped"]  # five artifact URIs were left out


def test_untrimmed_packet_is_not_clipped():
    bus, agent = make_bus()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid, work = start(bus, user, a)
    reply(bus, a, work, Intent.inform, text="Saved sources", artifacts=[f"https://example.com/s/{i:02d}" for i in range(20)])
    bus.hand_off(a, tid, HandoffBody(summary="Sources saved.", to="b-research"))
    packet = routed(bus, b)[-1].route["handoff"]
    assert len(packet["artifacts"]) == 20 and not packet["clipped"]
