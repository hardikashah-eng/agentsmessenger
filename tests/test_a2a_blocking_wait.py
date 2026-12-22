"""A2A message/send with configuration.blocking: the wait is capped, and bad timeouts are refused before anything is sent."""

import asyncio
import math

import pytest

import agentsmessenger.a2a as a2a_mod
from agentsmessenger import Bus, Store
from agentsmessenger.a2a import MAX_BLOCKING_WAIT_S, blocking_wait_seconds
from agentsmessenger.models import AgentCard
from agentsmessenger.router import RouterConfig


class _FakeClock:
    """Stands in for time.monotonic and asyncio.sleep, so a long wait passes instantly."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay
        self.slept += delay
        if self.slept > 10 * MAX_BLOCKING_WAIT_S:
            raise AssertionError(f"message/send kept the request open for {self.slept:.0f} s")


def _send_rpc(bus, caller, target, configuration):
    """Call the message/send handler behind POST /a2a/{agent}, without the HTTP layer."""
    msg = {"kind": "message", "role": "user", "parts": [{"kind": "text", "text": "add these"}]}
    params = {"message": msg, "configuration": configuration}
    # pylint: disable-next=protected-access  # the RPC handler is private; testing it skips needing an HTTP client
    return asyncio.run(a2a_mod._message_send(bus, caller, target, params))


@pytest.fixture(name="agents")
def agents_fixture():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    caller, _ = bus.register(AgentCard(name="caller"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["math.add"]))
    return bus, caller, worker


def test_huge_timeout_waits_at_most_the_cap(agents, monkeypatch):
    bus, caller, worker = agents
    clock = _FakeClock()
    monkeypatch.setattr("agentsmessenger.a2a.time.monotonic", clock.monotonic)
    monkeypatch.setattr("agentsmessenger.a2a.asyncio.sleep", clock.sleep)

    task = _send_rpc(bus, caller, worker, {"blocking": True, "timeoutSeconds": 1e9})

    # The worker never answers, so the call waits the whole cap and returns the task still submitted.
    assert task["status"]["state"] == "submitted"
    assert clock.slept == pytest.approx(MAX_BLOCKING_WAIT_S, abs=0.5)


BAD_TIMEOUTS = [math.nan, math.inf, -math.inf, -1, "nan", "soon", True, None, pytest.param(10 ** 400, id="huge-int")]


@pytest.mark.parametrize("timeout", BAD_TIMEOUTS)
def test_bad_timeout_is_refused_and_nothing_is_sent(agents, timeout):
    bus, caller, worker = agents
    with pytest.raises(ValueError, match="timeoutSeconds"):
        _send_rpc(bus, caller, worker, {"blocking": True, "timeoutSeconds": timeout})
    assert bus.store.list_threads() == []


def test_wait_seconds():
    assert blocking_wait_seconds({}) == 0
    assert blocking_wait_seconds({"blocking": False, "timeoutSeconds": math.nan}) == 0
    assert blocking_wait_seconds({"blocking": True}) == MAX_BLOCKING_WAIT_S
    assert blocking_wait_seconds({"blocking": True, "timeoutSeconds": 0}) == 0
    assert blocking_wait_seconds({"blocking": True, "timeoutSeconds": "2.5"}) == 2.5
    assert blocking_wait_seconds({"blocking": True, "timeoutSeconds": 86_400}) == MAX_BLOCKING_WAIT_S
