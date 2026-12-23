"""An owner can't claim work again once it has handed it in for review, or once it is closed.

Agent.run() starts every process at inbox cursor 0, so a restarted agent sees its old requests again.
Its claim used to succeed for any thread it owned, so it ran the handler again, posted a second
result and pulled the thread out of review. These tests drive the Bus directly (no server needed).
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.agent import Agent
from agentsmessenger.client import MessengerError
from agentsmessenger.guards import Forbidden, GuardError, NotFound
from agentsmessenger.models import AgentCard, AgentRecord, EnvelopeIn, ThreadState


def _setup() -> tuple[Bus, AgentRecord, AgentRecord, AgentRecord]:
    bus = Bus(Store())
    asker, _ = bus.register(AgentCard(name="asker", capabilities=[], owner="ann"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["text.summarize"], owner="wes"))
    reviewer, _ = bus.register(AgentCard(name="reviewer", capabilities=["verify"], owner="rio"))
    return bus, asker, worker, reviewer


def _ask(bus: Bus, asker: AgentRecord) -> tuple[str, int]:
    req = bus.send(asker, EnvelopeIn(intent="request", to={"capability": "text.summarize"},
                                     payload={"text": "a long text"}))
    return req.thread_id, req.seq


def _hand_in(bus: Bus, worker: AgentRecord, tid: str, seq: int) -> None:
    bus.claim(worker, tid)
    bus.set_state(worker, tid, ThreadState.working)
    bus.send(worker, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=seq, payload={"summary": "short"}))


def test_owner_cannot_claim_work_under_review() -> None:
    bus, asker, worker, reviewer = _setup()
    tid, seq = _ask(bus, asker)
    _hand_in(bus, worker, tid, seq)
    before = bus.get_thread(tid)
    assert before.state == ThreadState.verifying and before.verification["verifier"] == reviewer.id

    with pytest.raises(GuardError) as err:
        bus.claim(worker, tid)
    assert err.value.code == "already_claimed" and "verifying" in err.value.message
    after = bus.get_thread(tid)
    assert after.state == ThreadState.verifying
    assert after.verification["request_seq"] == before.verification["request_seq"]


def test_owner_cannot_claim_finished_work() -> None:
    bus, asker, worker, reviewer = _setup()
    tid, seq = _ask(bus, asker)
    _hand_in(bus, worker, tid, seq)
    request_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(reviewer, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=request_seq,
                                  payload={"verdict": "approve", "notes": "fine"}))
    assert bus.get_thread(tid).state == ThreadState.done

    with pytest.raises(GuardError) as err:
        bus.claim(worker, tid)
    assert "done" in err.value.message


def test_owner_still_reclaims_work_in_progress() -> None:
    """A claim retried after a lost response, or a revision sent back to the worker, still succeeds."""
    bus, asker, worker, reviewer = _setup()
    tid, seq = _ask(bus, asker)
    assert bus.claim(worker, tid).owner == worker.id
    assert bus.claim(worker, tid).state == ThreadState.claimed
    bus.set_state(worker, tid, ThreadState.working)
    assert bus.claim(worker, tid).state == ThreadState.working

    bus.send(worker, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=seq, payload={"summary": "short"}))
    request_seq = bus.get_thread(tid).verification["request_seq"]
    bus.send(reviewer, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=request_seq,
                                  payload={"verdict": "reject", "notes": "too short"}))
    assert bus.get_thread(tid).state == ThreadState.working  # sent back for a revision
    assert bus.claim(worker, tid).owner == worker.id


class _BusClient:
    """Just the SDK Client calls Agent.run makes, answered by a Bus in this process."""

    def __init__(self, bus: Bus, agent: AgentRecord) -> None:
        self.bus = bus
        self.agent = agent

    def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(*args)
        except GuardError as e:
            raise MessengerError(e.status, {"error": e.code, "message": e.message}) from e
        except Forbidden as e:
            raise MessengerError(403, str(e)) from e
        except NotFound as e:
            raise MessengerError(404, str(e)) from e

    def me(self) -> dict[str, Any]:
        return self.bus.store.get_agent(self.agent.id).model_dump(mode="json")

    def claim(self, thread_id: str) -> dict[str, Any]:
        return self._call(self.bus.claim, self.agent, thread_id).model_dump(mode="json")

    def set_state(self, thread_id: str, state: str, reason: str | None = None) -> dict[str, Any]:
        return self._call(self.bus.set_state, self.agent, thread_id, ThreadState(state), reason).model_dump(mode="json")

    def reply(self, envelope: dict[str, Any], intent: str, payload: dict[str, Any] | None = None,
              **kw: Any) -> dict[str, Any]:
        env = EnvelopeIn(intent=intent, thread_id=envelope["thread_id"], in_reply_to=envelope["seq"],
                         payload=payload or {}, **kw)
        return self._call(self.bus.send, self.agent, env).model_dump(mode="json")

    def listen(self, handler: Callable[[dict[str, Any]], None], after: int = 0, **_: Any) -> int:
        """A new process: replay the inbox from the cursor, as the SSE stream does, then stop."""
        for d in self.bus.inbox(self.agent, after):
            after = max(after, d.envelope.seq)
            handler(d.model_dump(mode="json"))
        return after


class _InlinePool:
    """Runs submitted work at once, so every handler has finished when run() returns."""

    def submit(self, fn: Callable[..., Any], *args: Any) -> None:
        fn(*args)

    def shutdown(self, *_: Any, **__: Any) -> None:
        """Nothing is left running: every handler ran inside submit()."""


def _start_agent(bus: Bus, worker: AgentRecord, calls: list[str]) -> None:
    agent = Agent(_BusClient(bus, worker))
    agent._pool = _InlinePool()  # pylint: disable=protected-access  # run handlers inline so the test is deterministic

    @agent.handles("text.summarize")
    def summarize(payload: dict[str, Any], _task: Any) -> dict[str, Any]:
        calls.append(payload["text"])
        return {"summary": payload["text"][:6]}

    agent.run()


def test_restarted_agent_does_not_redo_work_under_review() -> None:
    bus, asker, worker, _ = _setup()
    tid, _ = _ask(bus, asker)
    calls: list[str] = []

    _start_agent(bus, worker, calls)  # the first process does the work and hands it in
    under_review = bus.get_thread(tid)
    assert calls == ["a long text"]
    assert under_review.state == ThreadState.verifying

    _start_agent(bus, worker, calls)  # a restart replays the inbox from cursor 0
    assert calls == ["a long text"]
    after = bus.get_thread(tid)
    assert after.state == ThreadState.verifying
    assert after.verification["request_seq"] == under_review.verification["request_seq"]
    results = [m for m in bus.store.thread_messages(tid) if m.intent.value == "result" and m.sender == worker.id]
    assert len(results) == 1
