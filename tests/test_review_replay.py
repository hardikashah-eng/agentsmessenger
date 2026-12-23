"""A restarted reviewer doesn't re-run reviews that are already decided.

Agent.run() starts a new process at inbox cursor 0, so a restarted reviewer sees every
verification request it ever got. Workers lose the claim race on old work, but reviewers
don't claim: the reviewer ran its handler again (another model call) for each old request,
and a stale verdict posted on a thread that was still open was counted as spend.
These tests drive an in-process Bus through a minimal client (no server needed).
"""

from __future__ import annotations

from typing import Any, Callable

from agentsmessenger import Bus, Store
from agentsmessenger.agent import Agent, Verdict
from agentsmessenger.client import MessengerError
from agentsmessenger.guards import Forbidden, GuardError, NotFound
from agentsmessenger.models import AgentCard, AgentRecord, EnvelopeIn, ThreadState


class _InProcessClient:
    """The Client calls a reviewer makes, answered by a Bus in this process."""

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

    def thread(self, thread_id: str) -> dict[str, Any]:
        return self._call(self.bus.get_thread, thread_id).model_dump(mode="json")

    def reply(self, envelope: dict[str, Any], intent: str, payload: dict[str, Any] | None = None,
              **kw: Any) -> dict[str, Any]:
        env = EnvelopeIn(intent=intent, thread_id=envelope["thread_id"], in_reply_to=envelope["seq"],
                         payload=payload or {}, **kw)
        return self._call(self.bus.send, self.agent, env).model_dump(mode="json")

    def inbox_from_start(self) -> list[dict[str, Any]]:
        """What a new process's listen() replays: the whole inbox from cursor 0."""
        return [d.model_dump(mode="json") for d in self.bus.inbox(self.agent, 0, 500)]


class _Reviewer:
    """A reviewer agent whose handler counts its calls and returns a fixed verdict."""

    def __init__(self, bus: Bus, record: AgentRecord, approve: bool) -> None:
        self.calls: list[int] = []
        self.client = _InProcessClient(bus, record)
        self.approve = approve

    def start(self) -> None:
        """One process lifetime: a fresh Agent that replays the inbox, then waits for its reviews."""
        agent = Agent(self.client)  # type: ignore[arg-type]

        @agent.reviews()
        def check(payload: dict[str, Any], task: Any) -> Verdict:
            del payload
            self.calls.append(task.envelope["seq"])
            return Verdict(self.approve, "fine" if self.approve else "too short", cost_usd=0.25)

        assert check is agent.handlers["verify"]
        for delivery in self.client.inbox_from_start():
            agent._dispatch(delivery)  # pylint: disable=protected-access  # drive the agent without a listen loop
        agent._pool.shutdown(wait=True)  # pylint: disable=protected-access  # wait for the reviews it started


def _setup() -> tuple[Bus, AgentRecord, AgentRecord, AgentRecord]:
    bus = Bus(Store())
    asker, _ = bus.register(AgentCard(name="asker", capabilities=[], owner="ann"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["text.summarize"], owner="wes"))
    reviewer, _ = bus.register(AgentCard(name="reviewer", capabilities=["verify"], owner="rio"))
    return bus, asker, worker, reviewer


def _hand_in(bus: Bus, asker: AgentRecord, worker: AgentRecord) -> str:
    req = bus.send(asker, EnvelopeIn(intent="request", to={"capability": "text.summarize"}, payload={"text": "long"}))
    bus.claim(worker, req.thread_id)
    bus.set_state(worker, req.thread_id, ThreadState.working)
    bus.send(worker, EnvelopeIn(intent="result", thread_id=req.thread_id, in_reply_to=req.seq, payload={"summary": "s"}))
    return req.thread_id


def test_live_review_runs_once() -> None:
    bus, asker, worker, reviewer = _setup()
    tid = _hand_in(bus, asker, worker)
    request_seq = bus.get_thread(tid).verification["request_seq"]
    rev = _Reviewer(bus, reviewer, approve=True)
    rev.start()
    assert rev.calls == [request_seq]
    assert bus.get_thread(tid).state == ThreadState.done


def test_restarted_reviewer_skips_a_closed_review() -> None:
    bus, asker, worker, reviewer = _setup()
    tid = _hand_in(bus, asker, worker)
    rev = _Reviewer(bus, reviewer, approve=True)
    rev.start()
    spent = bus.get_thread(tid).spent_usd

    rev.start()  # the reviewer process restarts and replays its inbox
    assert len(rev.calls) == 1  # no second model call for a review that is already approved
    t = bus.get_thread(tid)
    assert t.state == ThreadState.done and t.spent_usd == spent


def test_restarted_reviewer_does_not_charge_a_stale_verdict() -> None:
    bus, asker, worker, reviewer = _setup()
    tid = _hand_in(bus, asker, worker)
    rev = _Reviewer(bus, reviewer, approve=False)
    rev.start()
    t = bus.get_thread(tid)
    assert t.state == ThreadState.working and t.verification["status"] == "rejected"
    spent, messages = t.spent_usd, t.message_count
    reviewer_cost = bus.store.stats(reviewer.id)["cost_usd"]

    rev.start()  # restarted while the worker revises: the old request is no longer pending
    assert len(rev.calls) == 1
    t = bus.get_thread(tid)
    assert t.spent_usd == spent and t.message_count == messages
    assert bus.store.stats(reviewer.id)["cost_usd"] == reviewer_cost


def test_replay_reviews_only_the_current_round() -> None:
    bus, asker, worker, reviewer = _setup()
    tid = _hand_in(bus, asker, worker)
    rev = _Reviewer(bus, reviewer, approve=False)
    rev.start()
    first = rev.calls[0]
    # The worker revises; a new result starts a new round, which goes back to the same reviewer.
    seq = int(bus.store.thread_messages(tid, 0, 100)[0].seq)
    bus.send(worker, EnvelopeIn(intent="result", thread_id=tid, in_reply_to=seq, payload={"summary": "longer"}))
    second = bus.get_thread(tid).verification["request_seq"]
    assert second != first and bus.get_thread(tid).verification["verifier"] == reviewer.id

    rev.approve = True
    rev.start()  # replays both requests: only the pending round runs
    assert rev.calls == [first, second]
    assert bus.get_thread(tid).state == ThreadState.done


def test_reviews_anyway_when_the_thread_cannot_be_read() -> None:
    bus, asker, worker, reviewer = _setup()
    tid = _hand_in(bus, asker, worker)
    rev = _Reviewer(bus, reviewer, approve=True)

    def unreachable(thread_id: str) -> dict[str, Any]:
        raise MessengerError(503, {"error": "unavailable", "message": f"can't read {thread_id} now"})

    rev.client.thread = unreachable  # type: ignore[method-assign]
    rev.start()
    assert len(rev.calls) == 1  # a failed read doesn't drop a live review
    assert bus.get_thread(tid).state == ThreadState.done
