"""The stdio MCP adapter must not run the SDK client's blocking HTTP calls on the event loop."""

import asyncio
import json
import threading

from agentsmessenger.client import MessengerError
from agentsmessenger.mcp_adapter import build_server


class SyncClient:
    """Stands in for the stdio Client: plain methods that block, like its httpx calls."""

    def __init__(self) -> None:
        self.woken = threading.Event()
        self.threads: list[int] = []

    def inbox(self, after: int, wait: float) -> list:
        self.threads.append(threading.get_ident())
        return [{"after": after, "woken": self.woken.wait(wait)}]

    def me(self) -> dict:
        self.threads.append(threading.get_ident())
        self.woken.set()
        return {"name": "listener"}

    def claim(self, thread_id: str) -> dict:
        raise MessengerError(409, {"error": "already_claimed", "thread": thread_id})


class AsyncClient:
    """Stands in for remote /mcp's in-process client, whose requests are coroutines."""

    def __init__(self) -> None:
        self.threads: list[int] = []

    async def _req(self, method: str, path: str) -> dict:
        self.threads.append(threading.get_ident())
        return {"method": method, "path": path}

    def me(self):
        return self._req("GET", "/v1/me")


def _text(result) -> str:
    """The tool's JSON string, from mcp 2.x (a result object) or 1.x (a list of content, maybe with structured output)."""
    content = getattr(result, "content", None)
    if content is None:
        content = result[0] if isinstance(result, tuple) else result
    return content[0].text


def test_long_poll_does_not_hold_up_other_tool_calls():
    client = SyncClient()
    server = build_server(client)

    async def both():
        return await asyncio.gather(server.call_tool("inbox", {"after": 7, "wait": 3}), server.call_tool("whoami", {}))

    inbox, whoami = asyncio.run(both())
    # On the event loop the long poll would block whoami until it timed out, and never see it arrive.
    assert json.loads(_text(inbox)) == [{"after": 7, "woken": True}]
    assert json.loads(_text(whoami)) == {"name": "listener"}
    assert threading.get_ident() not in client.threads


def test_errors_from_a_worker_thread_still_come_back_as_tool_results():
    server = build_server(SyncClient())
    out = json.loads(_text(asyncio.run(server.call_tool("claim", {"thread_id": "thr_x"}))))
    assert out == {"error": 409, "detail": {"error": "already_claimed", "thread": "thr_x"}}


def test_async_client_calls_stay_on_the_event_loop():
    client = AsyncClient()
    server = build_server(client)
    out = json.loads(_text(asyncio.run(server.call_tool("whoami", {}))))
    assert out == {"method": "GET", "path": "/v1/me"}
    assert client.threads == [threading.get_ident()]
