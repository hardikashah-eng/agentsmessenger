"""A2A proxy with streaming: a peer may answer message/stream with one direct Message and no task."""

import json

import httpx

from agentsmessenger.a2a import A2AClient, A2AProxy

PEER = "https://peer.example.test/a2a"
LEGACY_CARD = {"protocolVersion": "0.3.0", "capabilities": {"streaming": True}}
V1_CARD = {"capabilities": {"streaming": True},
           "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]}


class JournalMessenger:
    """The messenger calls the streaming path makes, with replies kept as the thread's journal."""

    def __init__(self) -> None:
        self.state = "open"
        self.replies: list[dict] = []
        self.states: list[str] = []
        self._by_key: dict[str, dict] = {}

    def thread(self, _thread_id):
        return {"owner": None, "state": self.state}

    def me(self):
        return {"id": "agt_proxy"}

    def claim(self, _thread_id):
        return None

    def set_state(self, _thread_id, state, _reason=None):
        self.states.append(state)
        self.state = state

    def messages(self, _thread_id, after=0):
        return [{"envelope": r} for r in self.replies if r["seq"] > after]

    def reply(self, envelope, intent, payload=None, text=None, idempotency_key=None):
        if idempotency_key in self._by_key:
            return self._by_key[idempotency_key]
        msg = {"seq": envelope["seq"] + len(self.replies) + 1, "sender": "agt_proxy", "in_reply_to": envelope["seq"],
               "intent": intent, "payload": payload or {}, "text": text}
        self.replies.append(msg)
        self._by_key[idempotency_key] = msg
        return msg


def _peer(card, events, methods):
    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json=card)
        body = json.loads(req.content)
        methods.append(body["method"])
        text = "".join(f"data: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': e})}\n\n" for e in events)
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
    return peer


def _remote(card, events, methods):
    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(_peer(card, events, methods))))
    remote.card()
    assert remote.streaming
    return remote


DELIVERY = {"envelope": {"seq": 7, "thread_id": "thr_1", "intent": "request", "sender_kind": "agent",
                         "payload": {"topic": "fixture"}, "text": "fixture question"}}


def _intents(messenger):
    return [r["intent"] for r in messenger.replies]


def test_legacy_streamed_direct_message_is_posted_as_the_result():
    methods: list[str] = []
    message = {"kind": "message", "messageId": "msg-1", "role": "agent",
               "parts": [{"kind": "text", "text": "fixture answer"}, {"kind": "data", "data": {"score": 3}}]}
    messenger = JournalMessenger()
    A2AProxy(messenger, _remote(LEGACY_CARD, [message], methods), poll_seconds=0, max_wait=1).handle(DELIVERY)

    assert methods == ["message/stream"]  # no tasks/get or resubscribe: there is no task
    assert _intents(messenger) == ["inform", "result"]
    result = messenger.replies[-1]
    assert result["text"] == "fixture answer"
    assert result["payload"]["score"] == 3
    assert result["payload"]["_a2a"]["a2a_message_id"] == "msg-1"
    assert result["payload"]["_a2a"]["a2a_state"] == "completed"
    assert messenger.states == ["working", "done"]


def test_v1_streamed_direct_message_is_posted_as_the_result():
    methods: list[str] = []
    message = {"message": {"messageId": "msg-2", "role": "ROLE_AGENT", "parts": [{"text": "v1 answer"}]}}
    messenger = JournalMessenger()
    A2AProxy(messenger, _remote(V1_CARD, [message], methods), poll_seconds=0, max_wait=1).handle(DELIVERY)

    assert methods == ["SendStreamingMessage"]
    assert _intents(messenger) == ["inform", "result"]
    assert messenger.replies[-1]["text"] == "v1 answer"
    assert not any(r["payload"]["_a2a"].get("kind") == "dispatch_unconfirmed" for r in messenger.replies)
    assert messenger.states == ["working", "done"]


def test_redelivery_after_a_crash_before_done_finishes_without_resending():
    methods: list[str] = []
    message = {"kind": "message", "messageId": "msg-3", "role": "agent", "parts": [{"kind": "text", "text": "once"}]}
    messenger = JournalMessenger()
    remote = _remote(LEGACY_CARD, [message], methods)
    A2AProxy(messenger, remote, poll_seconds=0, max_wait=1).handle(DELIVERY)
    messenger.state = "working"  # as if the proxy died after posting the result, before marking the thread done
    A2AProxy(messenger, remote, poll_seconds=0, max_wait=1).handle(DELIVERY)

    assert methods == ["message/stream"]
    assert _intents(messenger) == ["inform", "result"]
    assert messenger.state == "done"


def test_task_stream_still_reconciles_through_lookup():
    methods: list[str] = []
    task = {"kind": "task", "id": "task-9", "status": {"state": "working"}}
    done = {"kind": "status-update", "taskId": "task-9", "status": {"state": "completed"}, "final": True}

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json=LEGACY_CARD)
        body = json.loads(req.content)
        methods.append(body["method"])
        if body["method"] == "tasks/get":
            final = {**task, "status": {"state": "completed"},
                     "artifacts": [{"artifactId": "a", "parts": [{"kind": "text", "text": "task answer"}]}]}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": final})
        return _peer(LEGACY_CARD, [task, done], [])(req)

    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
    remote.card()
    messenger = JournalMessenger()
    A2AProxy(messenger, remote, poll_seconds=0, max_wait=1).handle(DELIVERY)

    assert methods == ["message/stream", "tasks/get"]
    assert messenger.replies[-1]["intent"] == "result"
    assert messenger.replies[-1]["text"] == "task answer"
    assert messenger.states == ["working", "done"]
