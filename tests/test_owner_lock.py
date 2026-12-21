"""An agent can't drop or swap its owner with its own token, so one owner's agents still can't review each other's work."""

from contextlib import suppress

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import Forbidden
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent


def _bus():
    return Bus(Store(), market=MarketConfig(explore_rate=0))


def _add(bus, name, caps=(), owner="", vendor="test"):
    agent, _token = bus.register(AgentCard(name=name, capabilities=list(caps), owner=owner, vendor=vendor))
    return agent


def _card(agent, **changes):
    """The agent's card as it would PUT it to /v1/me, with some fields changed."""
    fields = {"name": agent.name, "capabilities": agent.capabilities, "vendor": agent.vendor, "owner": agent.owner}
    return AgentCard(**{**fields, **changes})


def test_agent_token_cannot_drop_or_swap_its_owner():
    bus = _bus()
    rev = _add(bus, "alices-reviewer", ["code.review"], owner="alice")
    for owner in ("", "mallory"):
        with pytest.raises(Forbidden):
            bus.update_card(rev, _card(rev, owner=owner))
    assert bus.store.get_agent(rev.id).owner == "alice"


def test_card_without_owner_keeps_it_and_same_owner_is_fine():
    bus = _bus()
    rev = _add(bus, "alices-reviewer", ["code.review"], owner="alice")
    out = bus.update_card(rev, AgentCard(name="alices-reviewer", capabilities=["code.review", "code.task"]))
    assert out.owner == "alice" and out.capabilities == ["code.review", "code.task"]
    out = bus.update_card(out, _card(out, owner="alice", description="checks code"))
    assert out.owner == "alice" and out.description == "checks code"


def test_dropping_the_owner_does_not_let_a_same_owner_reviewer_check_the_work():
    bus = _bus()
    user = _add(bus, "user")
    coder = _add(bus, "coder", ["code.task"], owner="alice", vendor="openai")
    alices = _add(bus, "alices-reviewer", ["code.review"], owner="alice", vendor="anthropic")
    bobs = _add(bus, "bobs-reviewer", ["code.review"], owner="bob", vendor="openai")
    for agent in (alices, coder):  # on main both changes went through and alice's own reviewer was picked
        with suppress(Forbidden):
            bus.update_card(agent, _card(agent, owner=""))
    req = bus.send(user, EnvelopeIn(intent=Intent.request, to={"capability": "code.task"}, payload={"x": 1}))
    assert bus.get_thread(req.thread_id).assigned_to == coder.id
    bus.claim(coder, req.thread_id)
    bus.send(coder, EnvelopeIn(intent=Intent.result, thread_id=req.thread_id, in_reply_to=req.seq, payload={"code": "x = 1"}))
    assert bus.get_thread(req.thread_id).verification["verifier"] == bobs.id
