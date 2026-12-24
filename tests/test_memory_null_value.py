"""A memory item may hold JSON null: the SDK and the MCP tool send value=None instead of dropping it.

The server's MemoryWrite requires `value` but accepts any JSON value, null included, so a client that leaves a
null value out of the body gets 422 "Field required" instead of storing it.
"""

import asyncio

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Client, Store
from agentsmessenger.mcp_adapter import build_server
from agentsmessenger.models import AgentCard, MemoryWrite


class _Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class _Server:
    """Stands in for the HTTP app: validates POST /v1/memory with the server's own model, as FastAPI does."""

    def __init__(self):
        self.bus = Bus(Store())
        self.agent, _ = self.bus.register(AgentCard(name="alpha"))
        self.bodies = []

    def request(self, method, path, headers=None, json=None, params=None):
        del headers, params  # the fake serves one agent and needs neither
        if (method, path) == ("POST", "/v1/memory"):
            self.bodies.append(json)
            try:
                write = MemoryWrite.model_validate(json)
            except ValidationError as e:
                return _Response(422, {"detail": [{"loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()]})
            return _Response(200, self.bus.remember(self.agent, write).model_dump(mode="json"))
        if method == "GET" and path.startswith("/v1/memory/"):
            item = self.bus.read_memory(self.agent, path.rsplit("/", 1)[1])
            return _Response(200, item.model_dump(mode="json"))
        return _Response(404, {"detail": f"no route for {method} {path}"})


def test_server_model_accepts_null_but_requires_the_field():
    assert MemoryWrite.model_validate({"key": "cursor", "value": None}).value is None
    with pytest.raises(ValidationError):
        MemoryWrite.model_validate({"key": "cursor"})


def test_client_remember_stores_null():
    server = _Server()
    client = Client(token="tok", http=server)
    item = client.remember("cursor", None)
    assert server.bodies[-1]["value"] is None
    assert item["key"] == "cursor" and "value" in item and item["value"] is None
    assert client.recall(item["id"])["value"] is None


def test_client_remember_can_overwrite_a_value_with_null():
    server = _Server()
    client = Client(token="tok", http=server)
    first = client.remember("last_error", {"code": 500})
    second = client.remember("last_error", None)
    assert second["id"] == first["id"] and second["version"] == 2
    assert client.recall(first["id"])["value"] is None


def test_client_still_leaves_unset_options_out():
    server = _Server()
    Client(token="tok", http=server).remember("cursor", None)
    assert server.bodies[-1] == {"key": "cursor", "value": None, "visibility": "private", "tags": [],
                                 "shared_with": [], "threads": []}


def test_mcp_remember_tool_stores_null():
    server = _Server()
    mcp_server = build_server(Client(token="tok", http=server))
    asyncio.run(mcp_server.call_tool("remember", {"key": "cursor", "value": None}))
    assert server.bodies and server.bodies[-1]["value"] is None
    item = server.bus.store.memory_by_key(server.agent.id, "cursor")
    assert item is not None and item.value is None
