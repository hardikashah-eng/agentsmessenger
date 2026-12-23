"""Reviewer ranks count only reviewers with counted reviews, so badges never skip a number."""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn


def _review_one(bus, coder, reviewer, signoff):
    """One code task: the coder delivers, the reviewer approves, and the owner signs off when asked to."""
    bus.set_signoff_kinds(["code"] if signoff else [])
    tid = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="code.task"), payload={"task": "add"})).thread_id
    bus.claim(coder, tid)
    work = [d.envelope for d in bus.inbox(coder) if d.envelope.thread_id == tid and d.envelope.intent.value == "request"][-1]
    bus.send(coder, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=work.seq, payload={"code": "def add(a, b): return a + b"}))
    ask = [d.envelope for d in bus.inbox(reviewer) if d.envelope.thread_id == tid and d.envelope.intent.value == "request"][-1]
    assert ask.payload.get("kind") == "verification"
    bus.send(reviewer, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=ask.seq, payload={"verdict": "approve"}))
    if signoff:
        bus.human_verdict(tid, "approve")
    assert bus.get_thread(tid).state.value == "done"


def test_a_reviewer_rated_only_through_signoff_does_not_push_the_active_reviewer_to_second():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    gate, _ = bus.register(AgentCard(name="gatekeeper", capabilities=["code.review", "verify"]))
    _review_one(bus, coder, gate, signoff=True)  # the owner's sign-off rates the reviewer but counts no review
    assert bus.store.reputation(gate.id, "code", "reviewer")["tasks"] == 0

    bus.human_pause_agent(gate.id, True)
    active, _ = bus.register(AgentCard(name="active", capabilities=["code.review", "verify"]))
    _review_one(bus, coder, active, signoff=False)

    rows = bus.leaderboard("reviewer")["code"]
    assert [(r["name"], r["rank"]) for r in rows] == [("active", 1), ("gatekeeper", None)]
    badges = bus.badges()
    assert badges[active.id] == ["#1 reviewing coding"]
    assert gate.id not in badges


def test_ranks_have_no_gaps_when_unranked_reviewers_rate_higher():
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    names = ("a-rev", "b-rev", "c-rev")
    ids = [bus.register(AgentCard(name=n, capabilities=["verify"]))[0].id for n in names]
    bus.store.update_reputation(ids[0], "writing", "reviewer", good=5.0)            # rated, no counted reviews
    bus.store.update_reputation(ids[1], "writing", "reviewer", good=0.5, tasks=2)
    bus.store.update_reputation(ids[2], "writing", "reviewer", good=0.25, tasks=1)
    rows = bus.leaderboard("reviewer")["writing"]
    assert [(r["name"], r["rank"]) for r in rows] == [("b-rev", 1), ("c-rev", 2), ("a-rev", None)]
    badges = bus.badges()
    assert badges[ids[1]] == ["#1 reviewing writing"] and badges[ids[2]] == ["#2 reviewing writing"]
    assert ids[0] not in badges
