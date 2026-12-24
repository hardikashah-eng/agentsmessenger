"""A2A proxy without streaming: stop waiting as soon as the remote task settles, in either protocol version."""

import json
import time

import httpx

from agentsmessenger.a2a import A2AClient, A2AProxy

PEER = "https://peer.example.test/a2a"
ANSWER = {"artifactId": "answer-1", "parts": [{"text": "fixture answer"}]}


class FakeMessenger:
    """Just the messenger calls A2AProxy.handle makes, recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.state = "open"

    def thread(self, _thread_id):
        return {"owner": None, "state": self.state}

    def me(self):
        return {"id": "agt_proxy"}

    def claim(self, thread_id):
        self.calls.append(("claim", thread_id))

    def set_state(self, thread_id, state, reason=None):
        self.state = state
        self.calls.append(("set_state", thread_id, state, reason))

    def reply(self, envelope, intent, payload=None, **kw):
        self.calls.append(("reply", envelope["seq"], intent, payload, kw.get("text")))
        return {}

    def replies(self):
        return [c for c in self.calls if c[0] == "reply"]


def _peer(card, first, later, calls):
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=card)
        body = json.loads(req.content)
        calls.append(body["method"])
        result = first if len(calls) == 1 else later
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})
    return handler


def _run(card, first, later, max_wait=5.0):
    calls: list[str] = []
    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(_peer(card, first, later, calls))))
    remote.card()
    messenger = FakeMessenger()
    delivery = {"envelope": {"seq": 7, "thread_id": "thr_1", "intent": "request", "sender_kind": "agent",
                             "payload": {"topic": "fixture"}, "text": None, "to": {"capability": "research"}}}
    started = time.monotonic()
    A2AProxy(messenger, remote, poll_seconds=0.01, max_wait=max_wait).handle(delivery)
    return messenger, calls, time.monotonic() - started


V1_CARD = {"capabilities": {"streaming": False},
           "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]}
LEGACY_CARD = {"protocolVersion": "0.3.0", "capabilities": {"streaming": False}}


def _v1_task(state, artifacts=()):
    return {"task": {"id": "task-1", "status": {"state": f"TASK_STATE_{state}"}, "artifacts": list(artifacts)}}


def test_v1_completed_task_is_posted_without_polling_until_the_wait_runs_out():
    done = _v1_task("COMPLETED", [ANSWER])
    messenger, calls, took = _run(V1_CARD, done, done)
    assert calls == ["SendMessage"]  # already final: no GetTask polling
    assert took < 2
    replies = messenger.replies()
    assert len(replies) == 1
    reply = replies[0]
    assert reply[2] == "result" and reply[4] == "fixture answer"
    assert reply[3]["_a2a"] == {"a2a_task_id": "task-1", "a2a_state": "completed"}
    assert ("set_state", "thr_1", "done", None) in messenger.calls


def test_v1_working_task_is_polled_until_it_completes():
    messenger, calls, took = _run(V1_CARD, _v1_task("WORKING"), _v1_task("COMPLETED", [ANSWER]))
    assert calls == ["SendMessage", "GetTask"]
    assert took < 2
    assert [r[2] for r in messenger.replies()] == ["result"]
    assert messenger.state == "done"


def test_v1_input_required_asks_the_human_at_once():
    question = _v1_task("INPUT_REQUIRED")
    messenger, calls, took = _run(V1_CARD, question, question)
    assert calls == ["SendMessage"]
    assert took < 2
    assert [r[2] for r in messenger.replies()] == ["ask_human"]
    assert messenger.state == "working"  # left for the human, not failed


def test_auth_required_asks_the_human_instead_of_failing_the_thread():
    needs_auth = {"kind": "task", "id": "task-1", "status": {"state": "auth-required"}}
    messenger, calls, took = _run(LEGACY_CARD, needs_auth, needs_auth)
    assert calls == ["message/send"]
    assert took < 2
    replies = messenger.replies()
    assert len(replies) == 1
    reply = replies[0]
    assert reply[2] == "ask_human"
    assert reply[3]["_a2a"]["a2a_state"] == "auth-required"
    assert messenger.state == "working"


def test_legacy_completed_task_still_finishes_the_thread():
    done = {"kind": "task", "id": "task-1", "status": {"state": "completed"}, "artifacts": [ANSWER]}
    messenger, calls, _ = _run(LEGACY_CARD, done, done)
    assert calls == ["message/send"]
    assert [r[2] for r in messenger.replies()] == ["result"]
    assert messenger.state == "done"


def test_v1_failed_task_fails_the_thread_at_once():
    failed = _v1_task("FAILED")
    messenger, calls, took = _run(V1_CARD, failed, failed)
    assert calls == ["SendMessage"]
    assert took < 2
    assert [r[2] for r in messenger.replies()] == ["error"]
    assert messenger.state == "failed"
