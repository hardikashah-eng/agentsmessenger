"""A delegated token is scoped to one thread, so an idempotency key can't reach the agent's other threads."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.delegation import Delegations, OwnerDelegationIn
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


@pytest.fixture
def world():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"))
    user, _ = bus.register(AgentCard(name="user", capabilities=[], cost_hint_usd=0.01, vendor="test"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=0.01, vendor="test"))
    threads = []
    for task in ("add(a, b)", "sub(a, b)"):
        env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": task})
        tid = bus.send(user, env).thread_id
        bus.claim(coder, tid)
        threads.append(tid)
    dl = Delegations(bus)
    body = OwnerDelegationIn(agent="coder", thread_id=threads[0], on_behalf_of="alice@example.com")
    token = dl.issue(coder, body, "human").token
    return bus, dl, coder, threads, token


def test_a_key_used_in_another_thread_is_refused_and_never_returns_that_envelope(world):
    bus, dl, coder, (t1, t2), token = world
    bus.send(coder, EnvelopeIn(intent=Intent.inform, thread_id=t2, text="private to t2", idempotency_key="progress-1"))
    before = [m.seq for m in bus.store.thread_messages(t1)]
    with pytest.raises(GuardError) as err:
        dl.send(token, {"intent": "inform", "text": "half done", "idempotency_key": "progress-1"})
    assert (err.value.code, err.value.status) == ("idempotency_key_in_use", 409)
    assert "private to t2" not in err.value.message
    assert [m.seq for m in bus.store.thread_messages(t1)] == before  # nothing sent, nothing swapped in
    assert dl.listing()[0]["uses"] == 0 and dl.listing()[0]["sent"] == []


def test_a_retry_in_the_token_thread_still_returns_the_first_send(world):
    _, dl, _, (t1, _), token = world
    first = dl.send(token, {"intent": "inform", "text": "half done", "idempotency_key": "progress-1"})
    again = dl.send(token, {"intent": "inform", "text": "half done", "idempotency_key": "progress-1"})
    assert first.thread_id == t1 and again.seq == first.seq
    assert dl.listing()[0]["uses"] == 1 and dl.listing()[0]["sent"] == [first.seq]


def test_a_key_the_agent_used_in_the_same_thread_behaves_as_before(world):
    bus, dl, coder, (t1, _), token = world
    own = bus.send(coder, EnvelopeIn(intent=Intent.inform, thread_id=t1, text="mine", idempotency_key="k"))
    assert dl.send(token, {"intent": "inform", "text": "mine", "idempotency_key": "k"}).seq == own.seq


def test_a_fresh_key_sends_normally(world):
    bus, dl, coder, (t1, t2), token = world
    bus.send(coder, EnvelopeIn(intent=Intent.inform, thread_id=t2, text="other", idempotency_key="progress-1"))
    sent = dl.send(token, {"intent": "inform", "text": "half done", "idempotency_key": "progress-2"})
    assert sent.thread_id == t1 and sent.text == "half done" and sent.on_behalf_of == "alice@example.com"
