"""The MCP inbox, check_in and search_memory tools keep wait and limit inside what the REST routes accept."""

import ast
import asyncio
import math
from pathlib import Path

import pytest

from agentsmessenger import mcp_adapter
from agentsmessenger.mcp_adapter import build_server

SERVER_PY = Path(mcp_adapter.__file__).with_name("server.py")


class FakeClient:
    """Records what the tools hand to the SDK client, and refuses what the routes would refuse."""

    def __init__(self):
        self.calls = []

    def inbox(self, after=0, wait=0):
        assert 0 <= wait <= 30, f"/v1/inbox would answer 422 for wait={wait}"
        self.calls.append(("inbox", after, wait))
        return []

    def check_in(self, limit=50, ack=True):
        assert 1 <= limit <= 200, f"/v1/checkin would answer 422 for limit={limit}"
        self.calls.append(("check_in", limit, ack))
        return {"new": [], "todo": {}}

    def memories(self, **filters):
        assert 1 <= filters["limit"] <= 500, f"/v1/memory would answer 422 for limit={filters['limit']}"
        self.calls.append(("memories", filters["limit"]))
        return []


def call_tool(name, args):
    fake = FakeClient()
    asyncio.run(build_server(fake).call_tool(name, args))
    return fake.calls


@pytest.mark.parametrize("asked, sent", [
    (60, 30),
    (31, 30),
    (1e9, 30),
    (math.inf, 30),
    (-1, 0),
    (0, 0),
    (2.5, 2.5),
    (30, 30),
])
def test_inbox_sends_a_wait_the_server_accepts(asked, sent):
    assert call_tool("inbox", {"after": 7, "wait": asked}) == [("inbox", 7, sent)]


def test_inbox_nan_wait_does_not_wait():
    calls = call_tool("inbox", {"wait": math.nan})
    wait = calls[0][2]
    assert len(calls) == 1 and wait == 0 and not math.isnan(wait)


def test_inbox_default_wait_is_unchanged():
    assert call_tool("inbox", {}) == [("inbox", 0, 0)]


@pytest.mark.parametrize("asked, sent", [(500, 200), (201, 200), (200, 200), (50, 50), (1, 1), (0, 1), (-3, 1)])
def test_check_in_sends_a_limit_the_server_accepts(asked, sent):
    assert call_tool("check_in", {"limit": asked, "ack": False}) == [("check_in", sent, False)]


def test_check_in_default_limit_is_unchanged():
    assert call_tool("check_in", {}) == [("check_in", 50, True)]


@pytest.mark.parametrize("asked, sent", [(1000, 500), (501, 500), (500, 500), (20, 20), (0, 1), (-1, 1)])
def test_search_memory_sends_a_limit_the_server_accepts(asked, sent):
    assert call_tool("search_memory", {"q": "x", "limit": asked}) == [("memories", sent)]


def test_search_memory_default_limit_is_unchanged():
    assert call_tool("search_memory", {}) == [("memories", 20)]


def _query_bounds(route, param):
    """The ge/le of one Query(...) parameter of a route function in server.py, read from the source."""
    for node in ast.walk(ast.parse(SERVER_PY.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == route:
            args = node.args.args
            defaults = dict(zip([a.arg for a in args[len(args) - len(node.args.defaults):]], node.args.defaults))
            query = defaults[param]
            return {k.arg: ast.literal_eval(k.value) for k in query.keywords if k.arg in ("ge", "le")}
    raise AssertionError(f"no route function {route} in server.py")


@pytest.mark.parametrize("route, param, low, cap", [
    ("inbox", "wait", 0, "INBOX_MAX_WAIT_S"),
    ("checkin", "limit", 1, "CHECK_IN_MAX_LIMIT"),
    ("list_memory", "limit", 1, "MEMORY_MAX_LIMIT"),
])
def test_adapter_bounds_match_the_routes(route, param, low, cap):
    assert _query_bounds(route, param) == {"ge": low, "le": getattr(mcp_adapter, cap)}
