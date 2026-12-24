"""A2A proxy without streaming: a peer may answer message/send with a direct Message instead of a Task."""

import json

import httpx

from agentsmessenger.a2a import A2AClient, A2AProxy

PEER = "https://peer.example.test/a2a"
LEGACY_CARD = {"protocolVersion": "0.3.0", "capabilities": {"streaming": False}}
V1_CARD = {"capabilities": {"streaming": False},
           "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]}


class RecordingMessenger:
    """Only the messenger calls A2AProxy.handle makes, recorded in order."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def thread(self, _thread_id):
        return {"owner": None, "state": "open"}

    def me(self):
        return {"id": "agt_proxy"}

    def claim(self, thread_id):
        self.calls.append(("claim", thread_id))

    def set_state(self, thread_id, state, reason=None):
        self.calls.append(("set_state", thread_id, state, reason))

    def reply(self, envelope, intent, payload=None, **kw):
        self.calls.append(("reply", envelope["seq"], intent, payload, kw.get("text")))
        return {}


def _handle(card, result):
    methods: list[str] = []

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json=card)
        body = json.loads(req.content)
        methods.append(body["method"])
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
    remote.card()
    messenger = RecordingMessenger()
    delivery = {"envelope": {"seq": 7, "thread_id": "thr_1", "intent": "request", "sender_kind": "agent",
                             "payload": {"topic": "fixture"}, "text": "fixture question"}}
    A2AProxy(messenger, remote, poll_seconds=0.01, max_wait=1).handle(delivery)
    return messenger.calls, methods


def test_legacy_direct_message_is_posted_as_the_result():
    message = {"kind": "message", "messageId": "msg-1", "role": "agent",
               "parts": [{"kind": "text", "text": "fixture answer"}]}
    calls, methods = _handle(LEGACY_CARD, message)
    assert methods == ["message/send"]  # nothing to poll
    assert calls == [
        ("claim", "thr_1"),
        ("set_state", "thr_1", "working", None),
        ("reply", 7, "result", {"_a2a": {"a2a_message_id": "msg-1", "a2a_state": "completed"}}, "fixture answer"),
        ("set_state", "thr_1", "done", None),
    ]


def test_v1_direct_message_keeps_its_data_parts():
    message = {"message": {"messageId": "msg-2", "role": "ROLE_AGENT",
                           "parts": [{"text": "fixture answer"}, {"data": {"score": 3}}]}}
    calls, methods = _handle(V1_CARD, message)
    assert methods == ["SendMessage"]
    replies = [c for c in calls if c[0] == "reply"]
    assert replies == [("reply", 7, "result", {"score": 3, "_a2a": {"a2a_message_id": "msg-2", "a2a_state": "completed"}},
                        "fixture answer")]
    assert calls[-1] == ("set_state", "thr_1", "done", None)
    assert not any("proxy error" in str(c) for c in calls)


def test_a_task_reply_still_goes_through_the_task_path():
    task = {"kind": "task", "id": "task-1", "status": {"state": "completed"},
            "artifacts": [{"artifactId": "a1", "parts": [{"kind": "text", "text": "fixture answer"}]}]}
    calls, methods = _handle(LEGACY_CARD, task)
    assert methods == ["message/send"]
    replies = [c for c in calls if c[0] == "reply"]
    assert replies == [("reply", 7, "result", {"_a2a": {"a2a_task_id": "task-1", "a2a_state": "completed"}}, "fixture answer")]
    assert calls[-1] == ("set_state", "thr_1", "done", None)
