"""examples/two_agents.py works when it is run again against the same messenger.

Each run registers a fresh "summarizer-<time>" because the name "summarizer" is taken, but it used
to ask for the text.summarize capability, so the router could give the work to the "summarizer" an
earlier run registered, which nobody runs any more. The new summarizer's claim was refused, no
result came, and the script crashed with IndexError on `ctx["latest_results"][-1]`. It also waited
for "done", which a thread only reaches after its result is reviewed, so every run sat out the full
ten seconds.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import importlib.util
import time
from pathlib import Path

import pytest

from agentsmessenger import Bus, MessengerError, Store
from agentsmessenger.guards import Forbidden, GuardError, NotFound
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, ThreadState

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "two_agents.py"
REFUSED = (GuardError, Forbidden, NotFound)


class BusClient:
    """The SDK calls two_agents.py makes, served by an in-process Bus instead of a running server."""

    bus: Bus

    def __init__(self, _url, _token):
        self.agent = None

    def _call(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except REFUSED as e:
            raise MessengerError(409, str(e)) from e

    def register(self, name, capabilities, **card):
        self.agent, _ = self._call(self.bus.register, AgentCard(name=name, capabilities=capabilities, **card))
        return {"agent": self.agent.model_dump(mode="json")}

    def me(self):
        return self.agent.model_dump(mode="json")

    def find(self, capability=None):
        return [a.model_dump(mode="json") for a in self.bus.find_agents(capability)]

    def send(self, intent, *, to_agent=None, to_capability=None, **fields):
        to = {"agent": to_agent} if to_agent else {"capability": to_capability} if to_capability else {}
        env = EnvelopeIn(intent=intent, to=to, **fields)
        return self._call(self.bus.send, self.agent, env).model_dump(mode="json")

    def request(self, capability, payload, **kw):
        return self.send("request", to_capability=capability, payload=payload, **kw)

    def reply(self, envelope, intent, payload=None, **kw):
        return self.send(intent, thread_id=envelope["thread_id"], in_reply_to=envelope["seq"], payload=payload or {}, **kw)

    def claim(self, thread_id):
        return self._call(self.bus.claim, self.agent, thread_id).model_dump(mode="json")

    def set_state(self, thread_id, state):
        return self._call(self.bus.set_state, self.agent, thread_id, ThreadState(state)).model_dump(mode="json")

    def thread(self, thread_id):
        return self.bus.get_thread(thread_id).model_dump(mode="json")

    def context(self, thread_id):
        return self.bus.context_pack(self.agent, thread_id).model_dump(mode="json")

    def listen(self, handler, wait=20, stop=lambda: False):
        after = 0
        while not stop():
            for d in self.bus.inbox(self.agent, after):
                after = max(after, d.envelope.seq)
                handler(d.model_dump(mode="json"))
            time.sleep(min(wait, 0.01))


@pytest.fixture
def example(monkeypatch):
    monkeypatch.setenv("AMSG_OBSERVER_TOKEN", "obs_test")
    spec = importlib.util.spec_from_file_location("amsg_example_two_agents", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    monkeypatch.setattr(BusClient, "bus", bus, raising=False)
    monkeypatch.setattr(module, "Client", BusClient)
    return module, bus


def _summarize_threads(bus):
    return [t for t in bus.store.list_threads() if t.subject == "Summarize the design note"]


def test_a_second_run_gets_its_result_from_the_summarizer_it_started(example, capsys):
    module, bus = example
    module.main()
    first = _summarize_threads(bus)
    assert len(first) == 1
    bus.human_verdict(first[0].id, "approve")  # the owner approves the first run's result in the viewer
    capsys.readouterr()

    assert module.main() == 0  # used to: assigned to the first run's summarizer, then IndexError
    out = capsys.readouterr().out
    assert "Result: {'summary':" in out
    second = next(t for t in _summarize_threads(bus) if t.id != first[0].id)
    owner = bus.store.get_agent(second.owner)
    assert owner.name.startswith("summarizer-")


def test_main_returns_once_the_result_is_posted_without_waiting_for_review(example):
    module, _ = example
    started = time.monotonic()
    assert module.main() == 0
    assert time.monotonic() - started < 5  # the result is in; the review can take as long as it likes


def test_no_result_is_reported_instead_of_crashing(example, monkeypatch, capsys):
    module, _ = example
    monkeypatch.setattr(module, "summarizer_agent", lambda *_: None)  # nobody does the work
    monkeypatch.setattr(module, "RESULT_TIMEOUT_S", 0.3, raising=False)
    assert module.main() == 1
    assert "No result yet" in capsys.readouterr().out


def test_wait_for_result_stops_when_the_thread_fails(example):
    module, bus = example
    planner = BusClient(None, None)
    planner.register("planner", [])
    worker = BusClient(None, None)
    worker.register("worker", ["text.summarize"])
    tid = planner.send("request", to_agent=worker.agent.id, payload={"text": "x"})["thread_id"]
    worker.claim(tid)
    worker.set_state(tid, "failed")
    started = time.monotonic()
    ctx = module.wait_for_result(planner, tid, timeout=30)
    assert ctx["thread"]["state"] == "failed"
    assert time.monotonic() - started < 5
    assert bus.get_thread(tid).state == ThreadState.failed
