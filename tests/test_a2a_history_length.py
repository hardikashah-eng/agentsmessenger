"""A2A historyLength: bad values are invalid params, refused before message/send sends anything."""

import asyncio
import json
import math

import pytest

import agentsmessenger.a2a as a2a_mod
from agentsmessenger import Bus, Store
from agentsmessenger.a2a import DEFAULT_HISTORY_LENGTH, requested_history
from agentsmessenger.models import AgentCard
from agentsmessenger.router import RouterConfig


def _send_rpc(bus, caller, target, configuration):
    """Call the message/send handler behind POST /a2a/{agent}, without the HTTP layer."""
    msg = {"kind": "message", "role": "user", "parts": [{"kind": "text", "text": "add these"}]}
    # pylint: disable-next=protected-access  # the RPC handler is private; testing it skips needing an HTTP client
    return asyncio.run(a2a_mod._message_send(bus, caller, target, {"message": msg, "configuration": configuration}))


def _get_rpc(bus, caller, params):
    # pylint: disable-next=protected-access  # the RPC handler is private; testing it skips needing an HTTP client
    return a2a_mod._tasks_get(bus, caller, params)


@pytest.fixture(name="agents")
def agents_fixture():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    caller, _ = bus.register(AgentCard(name="caller"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["math.add"]))
    return bus, caller, worker


# json.loads("1e400") is how an over-large JSON number arrives: float infinity, which int() can't convert.
BAD_LENGTHS = [json.loads("1e400"), -math.inf, math.nan, -1, 2.5, "ten", "-3", True, [5], {"n": 5}]


@pytest.mark.parametrize("length", BAD_LENGTHS)
def test_bad_history_length_is_invalid_params_and_nothing_is_sent(agents, length):
    bus, caller, worker = agents
    # ValueError is what the RPC handler answers as -32602; OverflowError (int(inf)) would be an HTTP 500.
    with pytest.raises(ValueError, match="historyLength"):
        _send_rpc(bus, caller, worker, {"historyLength": length})
    assert not bus.store.list_threads()


def test_configuration_that_is_not_an_object_is_refused_before_sending(agents):
    bus, caller, worker = agents
    with pytest.raises(ValueError, match="configuration"):
        _send_rpc(bus, caller, worker, ["historyLength", 5])
    assert not bus.store.list_threads()


@pytest.mark.parametrize("length", BAD_LENGTHS)
def test_tasks_get_refuses_bad_history_length(agents, length):
    bus, caller, worker = agents
    task = _send_rpc(bus, caller, worker, {})
    with pytest.raises(ValueError, match="historyLength"):
        _get_rpc(bus, caller, {"id": task["id"], "historyLength": length})


def test_good_history_lengths_still_work(agents):
    bus, caller, worker = agents
    task = _send_rpc(bus, caller, worker, {"historyLength": 0})
    assert not task["history"]
    for length in (1, 1.0, "1", 10 ** 400):
        got = _get_rpc(bus, caller, {"id": task["id"], "historyLength": length})
        assert [m["parts"][0]["text"] for m in got["history"]] == ["add these"]


def test_requested_history():
    assert requested_history(None) == DEFAULT_HISTORY_LENGTH
    assert requested_history({}) == DEFAULT_HISTORY_LENGTH
    assert requested_history({"historyLength": None}) == DEFAULT_HISTORY_LENGTH
    assert requested_history({"historyLength": 3}) == 3
    assert requested_history({"historyLength": 7.0}) == 7
    assert requested_history({"historyLength": " 12 "}) == 12
