"""A result posted into unclaimed work takes it only for an agent that could claim it.

Before this fix, any participant's result made it the thread's owner and worker: an agent the router had already
moved the work away from, the requester itself, or an invited bidder while bids were still open. That agent's result
was reviewed, and on approval it was paid the price agreed with someone else, while the assigned agent could no
longer claim the work."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.market import MarketConfig
from agentsmessenger.router import RouterConfig


def _bus():
    return Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))


def _agent(bus, name, caps, cost=None):
    return bus.register(AgentCard(name=name, capabilities=caps, cost_hint_usd=cost))[0]


def _ask(bus, sender, **kw):
    return bus.send(sender, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"), payload={"x": 1}, **kw))


def _result(bus, sender, thread_id, **payload):
    return bus.send(sender, EnvelopeIn(thread_id=thread_id, intent=Intent.result, payload=payload or {"answer": "done"}))


def _approve(bus, reviewer, thread_id):
    seq = bus.get_thread(thread_id).verification["request_seq"]
    bus.send(reviewer, EnvelopeIn(thread_id=thread_id, intent=Intent.result, in_reply_to=seq, payload={"verdict": "approve"}))


def test_late_result_from_an_earlier_agent_does_not_take_rerouted_work():
    bus = _bus()
    user = _agent(bus, "user", [])
    slow = _agent(bus, "slow", ["text.write"], 0.01)
    fast = _agent(bus, "fast", ["text.write"], 0.20)
    reviewer = _agent(bus, "rev", ["verify"])
    tid = _ask(bus, user).thread_id
    assert bus.get_thread(tid).assigned_to == slow.id
    bus.tick(utcnow() + timedelta(seconds=1000))  # slow never picked it up: the router moves it to fast
    t = bus.get_thread(tid)
    assert t.assigned_to == fast.id and t.routing["price_usd"] == 0.20 and slow.id in t.participants

    _result(bus, slow, tid, answer="late")
    t = bus.get_thread(tid)
    assert t.owner is None and t.state == ThreadState.open and not t.verification

    assert bus.claim(fast, tid).owner == fast.id  # the assigned agent can still take its work
    _result(bus, fast, tid)
    assert bus.get_thread(tid).verification["worker"] == fast.id
    _approve(bus, reviewer, tid)
    assert bus.get_thread(tid).state == ThreadState.done
    assert bus.store.balance(fast.id) == 0.20
    assert bus.store.balance(slow.id) == 0.0


def test_requester_cannot_post_its_own_result_into_routed_work():
    bus = _bus()
    user = _agent(bus, "user", [])
    writer = _agent(bus, "writer", ["text.write"], 0.05)
    _agent(bus, "rev", ["verify"])
    tid = _ask(bus, user).thread_id

    _result(bus, user, tid, answer="I did it myself")
    t = bus.get_thread(tid)
    assert t.owner is None and t.state == ThreadState.open and t.assigned_to == writer.id and not t.verification
    assert bus.claim(writer, tid).owner == writer.id


def test_bidder_cannot_skip_an_open_auction_by_posting_a_result():
    bus = _bus()
    user = _agent(bus, "user", [])
    bidder = _agent(bus, "bidder", ["text.write"], 0.05)
    _agent(bus, "other", ["text.write"], 0.06)
    _agent(bus, "rev", ["verify"])
    tid = _ask(bus, user, bidding="auction").thread_id
    assert bus.get_thread(tid).market["status"] == "open"

    _result(bus, bidder, tid, answer="skipping the auction")
    t = bus.get_thread(tid)
    assert t.owner is None and t.state == ThreadState.open and t.market["status"] == "open" and not t.verification


def test_the_assigned_agent_result_still_starts_a_review_without_a_claim():
    bus = _bus()
    user = _agent(bus, "user", [])
    writer = _agent(bus, "writer", ["text.write"], 0.05)
    reviewer = _agent(bus, "rev", ["verify"])
    tid = _ask(bus, user).thread_id

    _result(bus, writer, tid)
    t = bus.get_thread(tid)
    assert t.owner == writer.id and t.state == ThreadState.verifying and t.verification["verifier"] == reviewer.id
    _approve(bus, reviewer, tid)
    assert bus.store.balance(writer.id) == 0.05
