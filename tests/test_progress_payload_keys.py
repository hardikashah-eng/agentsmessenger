"""Task.progress payload keys are data: keys named text or self reach the bus as payload, not as Python arguments."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from types import SimpleNamespace
from typing import Any

import pytest

from agentsmessenger import Bus, Client, Store
from agentsmessenger.agent import Task
from agentsmessenger.models import Address, AgentCard, EnvelopeIn


class _Resp:
    status_code = 200

    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return self._body


class _BusHttp:
    """Stands in for the HTTP layer: a POST to /v1/messages goes straight to Bus.send as the given agent."""

    def __init__(self, bus: Bus, agent: Any) -> None:
        self.bus, self.agent = bus, agent

    def request(self, method: str, path: str, headers: Any = None, json: Any = None, **_: Any) -> _Resp:
        assert headers is not None and method == "POST" and path == "/v1/messages"
        env = self.bus.send(self.agent, EnvelopeIn.model_validate(json))
        return _Resp(env.model_dump(mode="json"))


@pytest.fixture
def worker_task():
    bus = Bus(Store())
    bus.register(AgentCard(name="alpha"))
    beta, _ = bus.register(AgentCard(name="beta"))
    asked = bus.send(beta, EnvelopeIn(to=Address(agent="alpha"), intent="request", payload={"doc": "spec"}))
    alpha = bus.store.get_agent("alpha")
    client = Client(http=_BusHttp(bus, alpha), token="x")
    task = Task(SimpleNamespace(client=client), asked.model_dump(mode="json"))
    return bus, task


def _last_inform(bus: Bus, thread_id: str) -> Any:
    informs = [e for e in bus.store.thread_messages(thread_id) if e.intent.value == "inform"]
    assert informs, "no inform message on the thread"
    return informs[-1]


def test_progress_payload_can_carry_a_text_key(worker_task):
    bus, task = worker_task
    task.progress("drafting", text="partial draft", step=2)
    sent = _last_inform(bus, task.thread_id)
    assert sent.text == "drafting"
    assert sent.payload == {"text": "partial draft", "step": 2}


def test_progress_payload_can_carry_a_self_key(worker_task):
    bus, task = worker_task
    task.progress("reviewing", self="reviewer")
    assert _last_inform(bus, task.thread_id).payload == {"self": "reviewer"}


def test_progress_without_payload_is_unchanged(worker_task):
    bus, task = worker_task
    task.progress("reading")
    sent = _last_inform(bus, task.thread_id)
    assert sent.text == "reading" and not sent.payload
