"""SSE stream limits: timeout and max_events of 0 mean no limit, and negative values never end a stream early."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import asyncio

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import _sse, create_app

OBS = "obs_test"


class _Connected:
    """Stands in for the request: the client never disconnects."""

    async def is_disconnected(self) -> bool:
        return False


class _MovingStore:
    """A store whose last_seq changes on every look, so _sse fetches on every tick."""

    def __init__(self) -> None:
        self.ticks = 0

    @property
    def last_seq(self) -> int:
        self.ticks += 1
        return self.ticks


class _FakeBus:
    def __init__(self) -> None:
        self.store = _MovingStore()


def _events(timeout: float, max_events: int, fetch, wall: float = 3.0) -> list[bytes]:
    """Run the SSE loop until it ends on its own (or `wall` seconds pass) and return the event frames."""
    frames: list[bytes] = []

    async def run() -> None:
        async for chunk in _sse(_Connected(), _FakeBus(), 0, fetch, timeout, max_events):
            frames.append(chunk)

    async def bounded() -> None:
        try:
            await asyncio.wait_for(run(), wall)
        except asyncio.TimeoutError:
            frames.append(b"<still open>")

    asyncio.run(bounded())
    return [f for f in frames if f.startswith(b"id:") or f == b"<still open>"]


def _backlog(n: int):
    def fetch(cursor: int) -> list[tuple[int, str, str]]:
        return [(seq, "delivery", "{}") for seq in range(cursor + 1, n + 1)]
    return fetch


def test_negative_max_events_does_not_stop_after_one_event():
    got = _events(timeout=0.5, max_events=-1, fetch=_backlog(3))
    assert got == [b"id: 1\nevent: delivery\ndata: {}\n\n", b"id: 2\nevent: delivery\ndata: {}\n\n",
                   b"id: 3\nevent: delivery\ndata: {}\n\n"]


def test_negative_timeout_does_not_close_an_empty_stream_at_once():
    calls = {"n": 0}

    def late(cursor: int) -> list[tuple[int, str, str]]:
        calls["n"] += 1
        return [(cursor + 1, "delivery", "{}")] if calls["n"] >= 3 else []

    got = _events(timeout=-1, max_events=1, fetch=late)
    assert got == [b"id: 1\nevent: delivery\ndata: {}\n\n"]


def test_zero_limits_keep_the_stream_open():
    got = _events(timeout=0, max_events=0, fetch=_backlog(2), wall=0.6)
    assert got[-1] == b"<still open>" and len(got) == 3


def test_positive_limits_still_end_the_stream():
    assert len(_events(timeout=0, max_events=2, fetch=_backlog(5))) == 2
    assert _events(timeout=0.3, max_events=0, fetch=_backlog(1))[-1] != b"<still open>"


# ------------------------------------------------------------------ HTTP

@pytest.fixture
def http():
    return TestClient(create_app(Bus(Store(), router=RouterConfig(verify=False)), observer_token=OBS))


@pytest.mark.parametrize("query", ["timeout=-1", "max_events=-1", "timeout=-0.5&max_events=1"])
def test_streams_refuse_negative_limits(http, query):
    token = Client(http=http, token=OBS).register("alpha", [])["token"]
    assert http.get(f"/v1/stream?token={token}&{query}").status_code == 422
    assert http.get(f"/v1/observe/stream?token={OBS}&{query}").status_code == 422
