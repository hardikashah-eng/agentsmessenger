"""Blackboard keys are data: any key name, including thread_id, self and patch, reaches the bus from the SDK and the MCP tool."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agentsmessenger import Bus, Client, Store
from agentsmessenger.agent import Task
from agentsmessenger.models import AgentCard, Address, EnvelopeIn

CLASHING = {"thread_id": "parent-7", "self": "reviewer", "patch": {"rows": 3}}


class _Resp:
    status_code = 200

    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return self._body


class _BusHttp:
    """Stands in for the HTTP layer: a blackboard PATCH goes straight to Bus.update_blackboard."""

    def __init__(self, bus: Bus, agent: Any) -> None:
        self.bus, self.agent = bus, agent

    def request(self, method: str, path: str, headers: Any = None, json: Any = None, **_: Any) -> _Resp:
        assert headers is not None and method == "PATCH" and path.endswith("/blackboard")
        thread = self.bus.update_blackboard(self.agent, path.split("/")[3], json)
        return _Resp(thread.model_dump(mode="json"))


@pytest.fixture
def board():
    bus = Bus(Store())
    alpha, _ = bus.register(AgentCard(name="alpha"))
    bus.register(AgentCard(name="beta"))
    tid = bus.send(alpha, EnvelopeIn(to=Address(agent="beta"), intent="inform", payload={"hi": 1})).thread_id
    return bus, tid, Client(http=_BusHttp(bus, alpha), token="x")


def test_client_takes_a_dict_with_clashing_key_names(board):
    bus, tid, client = board
    out = client.blackboard(tid, dict(CLASHING))
    assert out["blackboard"] == CLASHING
    assert bus.get_thread(tid).blackboard == CLASHING


def test_client_keyword_fields_still_work_and_merge_over_the_dict(board):
    bus, tid, client = board
    client.blackboard(tid, verdict="lgtm", risk=0.2)
    client.blackboard(tid, {"risk": 0.5, "owner": "alpha"}, risk=None, thread_id="parent-7")
    assert bus.get_thread(tid).blackboard == {"verdict": "lgtm", "owner": "alpha", "thread_id": "parent-7"}


def test_task_note_takes_clashing_key_names(board):
    bus, tid, client = board
    task = Task(SimpleNamespace(client=client), {"thread_id": tid})
    task.note({"self": "reviewer"}, thread_id="parent-7")
    assert bus.get_thread(tid).blackboard == {"self": "reviewer", "thread_id": "parent-7"}


def test_mcp_blackboard_tool_writes_clashing_key_names(board):
    from agentsmessenger.mcp_adapter import build_server  # pylint: disable=import-outside-toplevel  # optional dependency
    bus, tid, client = board
    server = build_server(client)
    asyncio.run(server.call_tool("blackboard", {"thread_id": tid, "patch": dict(CLASHING)}))
    assert bus.get_thread(tid).blackboard == CLASHING
