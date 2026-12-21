"""Claiming a request sent straight to an agent: only the thread's participants may take it."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import Forbidden
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState


def _direct_request():
    bus = Bus(Store())
    asker, _ = bus.register(AgentCard(name="asker", capabilities=["general"]))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["code"]))
    stranger, _ = bus.register(AgentCard(name="stranger", capabilities=["writing"]))
    env = bus.send(asker, EnvelopeIn(to=Address(agent="worker"), intent=Intent.request, text="fix the failing build"))
    return bus, worker, stranger, env.thread_id


def test_stranger_cannot_claim_a_request_sent_to_another_agent():
    bus, worker, stranger, thread_id = _direct_request()
    with pytest.raises(Forbidden):
        bus.read_thread(stranger, thread_id)
    with pytest.raises(Forbidden):
        bus.claim(stranger, thread_id)
    t = bus.get_thread(thread_id)
    assert t.owner is None and t.state == ThreadState.open
    assert stranger.id not in t.participants
    assert bus.claim(worker, thread_id).owner == worker.id


def test_addressee_of_a_human_request_can_still_claim_it():
    bus = Bus(Store())
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["code"]))
    env = bus.send(None, EnvelopeIn(to=Address(agent="worker"), intent=Intent.request, text="look at issue 12"))
    t = bus.claim(worker, env.thread_id)
    assert t.owner == worker.id and t.state == ThreadState.claimed
