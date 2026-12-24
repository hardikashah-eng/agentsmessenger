"""A peer's JSON-RPC `error` member that isn't an object is still a clean RPC error, never a proxy crash."""

import json

import httpx
import pytest

from agentsmessenger.a2a import A2AClient, A2AProxy
from agentsmessenger.a2a_stream import frames, rpc_result

PEER = "https://peer.example.test/a2a"
BAD_ERRORS = ["boom", 42, None, ["oops"], True]


class FakeMessenger:
    """Just enough of agentsmessenger.Client for A2AProxy.handle."""

    def __init__(self, state="pending"):
        self.state = state
        self.sent = []
        self.states = []

    def thread(self, _thread_id):
        return {"owner": None, "state": self.state}

    def me(self):
        return {"id": "agt_proxy"}

    def messages(self, _thread_id, _after=0):
        return []

    def claim(self, _thread_id):
        return {}

    def set_state(self, _thread_id, state, reason=None):
        self.states.append((state, reason))
        return {}

    def reply(self, _request, intent, payload, text=None, idempotency_key=None):
        self.sent.append({"intent": intent, "payload": payload, "text": text, "key": idempotency_key})
        return {"payload": payload}


def _request():
    return {"thread_id": "thr_1", "seq": 7, "intent": "request", "sender_kind": "agent",
            "payload": {"topic": "x"}, "text": None, "to": {"capability": "research"}}


def _remote(peer, streaming):
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"capabilities": {"streaming": streaming}})
        return peer(json.loads(req.content))
    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(handler)))
    remote.card()
    return remote


@pytest.mark.parametrize("error", BAD_ERRORS)
def test_rpc_result_raises_runtime_error_for_any_error_member(error):
    with pytest.raises(RuntimeError, match="A2A RPC error"):
        rpc_result({"jsonrpc": "2.0", "id": "r1", "error": error}, "r1")


@pytest.mark.parametrize("error", BAD_ERRORS)
def test_stream_frame_with_bad_error_member_is_a_runtime_error(error):
    encoded = json.dumps({"jsonrpc": "2.0", "id": "r1", "error": error})
    with pytest.raises(RuntimeError, match="A2A RPC error"):
        list(frames([f"data: {encoded}", ""], "r1"))


def test_object_error_keeps_its_code_and_does_not_echo_peer_text():
    with pytest.raises(RuntimeError) as caught:
        rpc_result({"jsonrpc": "2.0", "id": "r1", "error": {"code": -32001, "message": "secret detail"}}, "r1")
    assert str(caught.value) == "A2A RPC error -32001"
    with pytest.raises(RuntimeError) as caught:
        rpc_result({"jsonrpc": "2.0", "id": "r1", "error": "secret detail"}, "r1")
    assert "secret detail" not in str(caught.value)


def test_blocking_call_with_string_error_reports_an_rpc_error():
    remote = _remote(lambda body: httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": "boom"}),
                     streaming=False)
    with pytest.raises(RuntimeError, match="A2A RPC error"):
        remote.call("message/send", {})
    messenger = FakeMessenger()
    A2AProxy(messenger, remote, poll_seconds=0).handle({"envelope": _request()})
    assert [m["intent"] for m in messenger.sent] == ["error"]
    assert "A2A RPC error" in messenger.sent[0]["text"]
    assert "has no attribute" not in messenger.sent[0]["text"]
    assert messenger.states[-1] == ("failed", "proxy error")


def test_streamed_string_error_on_dispatch_hands_off_instead_of_crashing_the_proxy():
    def peer(body):
        frame = json.dumps({"jsonrpc": "2.0", "id": body["id"], "error": "boom"})
        return httpx.Response(200, text=f"data: {frame}\n\n", headers={"content-type": "text/event-stream"})

    messenger = FakeMessenger()
    A2AProxy(messenger, _remote(peer, streaming=True), poll_seconds=0).handle({"envelope": _request()})
    kinds = [m["payload"]["_a2a"]["kind"] for m in messenger.sent]
    assert kinds == ["dispatching", "dispatch_unconfirmed"]
    assert messenger.sent[-1]["intent"] == "ask_human"


def test_string_error_from_task_lookup_reports_an_interruption_instead_of_crashing():
    def peer(body):
        if body["method"] == "message/stream":
            frame = json.dumps({"jsonrpc": "2.0", "id": body["id"],
                                "result": {"kind": "task", "id": "task-1", "status": {"state": "working"}}})
            return httpx.Response(200, text=f"data: {frame}\n\n", headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": 500})

    messenger = FakeMessenger()
    A2AProxy(messenger, _remote(peer, streaming=True), poll_seconds=0).handle({"envelope": _request()})
    last = messenger.sent[-1]
    assert last["intent"] == "inform"
    assert last["payload"]["_a2a"] == {"kind": "bridge_interrupted", "task_id": "task-1"}
    assert "RuntimeError" in last["text"]
