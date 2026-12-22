"""A reused idempotency key never lets an agent past a thread's participant check."""

import asyncio

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import _message_send
from agentsmessenger.bus import Forbidden
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig


def _bus_with_private_thread():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    alpha, _ = bus.register(AgentCard(name="alpha"))
    beta, _ = bus.register(AgentCard(name="beta"))
    outsider, _ = bus.register(AgentCard(name="outsider"))
    private = bus.send(alpha, EnvelopeIn(to=Address(agent="beta"), intent=Intent.request,
                                         text="the launch date is March 3", payload={"launch": "03-03"}))
    # The outsider uses a key once in its own thread, so a later send with that key finds a prior envelope.
    bus.send(outsider, EnvelopeIn(to=Address(agent="beta"), intent=Intent.request, text="mine", idempotency_key="k1"))
    return bus, alpha, beta, outsider, private


def test_reused_key_into_another_agents_thread_is_refused():
    bus, _alpha, _beta, outsider, private = _bus_with_private_thread()
    with pytest.raises(Forbidden):
        bus.send(outsider, EnvelopeIn(thread_id=private.thread_id, intent=Intent.inform, text="hi", idempotency_key="k1"))
    assert outsider.id not in bus.get_thread(private.thread_id).participants


def test_a2a_message_send_with_reused_message_id_does_not_return_the_thread():
    bus, _alpha, beta, outsider, private = _bus_with_private_thread()
    params = {"message": {"taskId": private.thread_id, "messageId": "k1", "parts": [{"kind": "text", "text": "x"}]}}
    with pytest.raises(Forbidden):
        asyncio.run(_message_send(bus, outsider, beta, params))


def test_participant_retry_still_returns_the_first_envelope():
    bus, alpha, _beta, _outsider, private = _bus_with_private_thread()
    first = bus.send(alpha, EnvelopeIn(thread_id=private.thread_id, intent=Intent.inform, text="update", idempotency_key="u1"))
    again = bus.send(alpha, EnvelopeIn(thread_id=private.thread_id, intent=Intent.inform, text="update", idempotency_key="u1"))
    assert again.seq == first.seq
    assert bus.get_thread(private.thread_id).message_count == 2
