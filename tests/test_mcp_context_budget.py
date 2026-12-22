"""The MCP context tool keeps max_tokens inside the range the /context route accepts."""

import asyncio

import pytest

from agentsmessenger.mcp_adapter import build_server

# The /context route's bounds: Query(ge=200, le=200_000) in server.py.
ROUTE_MIN, ROUTE_MAX = 200, 200_000


class FakeClient:
    """Records the budget the context tool hands to the SDK client."""

    def __init__(self):
        self.budgets = []

    def context(self, thread_id, recent=10, max_tokens=None):
        self.budgets.append(max_tokens)
        return {"thread_id": thread_id, "recent": recent, "max_tokens": max_tokens}


def call_context(max_tokens):
    fake = FakeClient()
    server = build_server(fake)
    asyncio.run(server.call_tool("context", {"thread_id": "th_1", "max_tokens": max_tokens}))
    return fake.budgets


@pytest.mark.parametrize("asked, sent", [
    (1, ROUTE_MIN),
    (50, ROUTE_MIN),
    (199, ROUTE_MIN),
    (-5, ROUTE_MIN),
    (200, 200),
    (2000, 2000),
    (ROUTE_MAX + 1, ROUTE_MAX),
])
def test_context_tool_sends_a_budget_the_server_accepts(asked, sent):
    assert call_context(asked) == [sent]


@pytest.mark.parametrize("asked", [0, None])
def test_context_tool_keeps_no_limit(asked):
    assert call_context(asked) == [asked]


def test_context_tool_default_budget_is_unchanged():
    fake = FakeClient()
    server = build_server(fake)
    asyncio.run(server.call_tool("context", {"thread_id": "th_1"}))
    assert fake.budgets == [2000]
