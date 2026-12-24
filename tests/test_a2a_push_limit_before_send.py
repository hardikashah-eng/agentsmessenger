"""A push config over the limit refuses message/send and message/stream before any work is created."""

import asyncio

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import inbound_a2a
from agentsmessenger.a2a_inbound import InboundLimits, RpcError
from agentsmessenger.bus import NotFound
from agentsmessenger.models import AgentCard
from agentsmessenger.router import RouterConfig

HOOK = "https://hooks.example.com/a2a"
ISSUER = "https://messenger.example.test/a2a/worker"


class Hub:
    def __init__(self, **limits) -> None:
        self.bus = Bus(Store(), router=RouterConfig(verify=False))
        self.worker, _ = self.bus.register(AgentCard(name="worker", capabilities=["math"]))
        self.caller, _ = self.bus.register(AgentCard(name="caller"))
        self.hub = inbound_a2a(self.bus, limits=InboundLimits(**limits), post=lambda *_: 200,
                               resolve=lambda _host, _port: ["93.184.216.34"], jitter=lambda: 0.0)
        self.hub.background = False

    @staticmethod
    def params(text: str, config_id: str | None = None, task_id: str | None = None) -> dict:
        msg = {"kind": "message", "role": "user", "messageId": f"m-{text}", "parts": [{"kind": "text", "text": text}]}
        if task_id:
            msg["taskId"] = task_id
        push = {"url": HOOK, **({"id": config_id} if config_id else {})}
        return {"message": msg, "configuration": {"pushNotificationConfig": push}}

    async def handle(self, method: str, params: dict):
        return await self.hub.handle(1, method, self.caller, self.worker, params, issuer=ISSUER)

    def call(self, method: str, params: dict):
        return asyncio.run(self.handle(method, params))

    def threads(self) -> int:
        return len(self.bus.store.list_threads())

    def messages(self, task_id: str) -> int:
        return len(self.bus.store.thread_messages(task_id, 0, 100))


@pytest.mark.parametrize("method", ["message/send", "message/stream"])
def test_full_server_refuses_before_creating_a_task(method):
    h = Hub(configs_total=1)
    h.call("message/send", h.params("first"))
    assert h.threads() == 1
    with pytest.raises(RpcError, match="too many push configs"):
        h.call(method, h.params("second"))
    assert h.threads() == 1  # the refused request started no work the caller can't see


def test_full_task_refuses_a_follow_up_before_it_is_appended():
    h = Hub(configs_per_task=1)
    tid = h.call("message/send", h.params("first", "one"))[1]["id"]
    before = h.messages(tid)
    with pytest.raises(RpcError, match="at most 1 push configs per task"):
        h.call("message/send", h.params("again", "two", task_id=tid))
    assert h.messages(tid) == before


def test_replacing_own_config_on_a_full_task_still_sends():
    h = Hub(configs_per_task=1, configs_total=1)
    tid = h.call("message/send", h.params("first", "one"))[1]["id"]
    before = h.messages(tid)
    assert h.call("message/send", h.params("again", "one", task_id=tid))[1]["id"] == tid
    assert h.messages(tid) == before + 1
    configs = h.call("tasks/pushNotificationConfig/list", {"id": tid})[1]
    assert [c["pushNotificationConfig"]["id"] for c in configs] == ["one"]


def test_a_failed_send_gives_its_slot_back():
    h = Hub(configs_total=1)
    with pytest.raises(NotFound):
        h.call("message/send", h.params("lost", task_id="no-such-task"))
    h.call("message/send", h.params("first"))  # the slot the failed send held is free again
    assert h.threads() == 1


def test_a_send_in_flight_holds_its_slot():
    h = Hub(configs_total=1)
    gate = asyncio.Event()
    real = h.hub.send

    async def slow_send(*args):
        await gate.wait()
        return await real(*args)

    h.hub.send = slow_send

    async def race():
        first = asyncio.ensure_future(h.handle("message/send", h.params("first")))
        await asyncio.sleep(0)  # the first send now holds the only slot and waits
        try:
            with pytest.raises(RpcError, match="too many push configs"):
                await asyncio.wait_for(h.handle("message/send", h.params("second")), 2)  # refused, not left waiting
        finally:
            gate.set()
        return await first

    task = asyncio.run(race())[1]
    assert h.threads() == 1
    assert len(h.call("tasks/pushNotificationConfig/list", {"id": task["id"]})[1]) == 1
