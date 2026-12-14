"""A synthetic A2A peer exercises the actual Messenger HTTP/client path."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.a2a import A2AClient, A2AProxy
from agentsmessenger.a2a_stream import frames
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

PEER = "https://peer.example.test/a2a"
ART = {"artifactId": "answer-1", "parts": [{"text": "fixture answer"}]}


def _task(state, artifacts=()):
    return {"id": "task-1", "status": {"state": f"TASK_STATE_{state}"}, "artifacts": list(artifacts)}


def test_finished_while_disconnected_is_reconciled_twice_without_duplicates(tmp_path):
    calls = []

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json={"capabilities": {"streaming": True},
                                            "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]})
        body = json.loads(req.content)
        method = body["method"]
        calls.append(method)

        def result(value):
            return {"jsonrpc": "2.0", "id": body["id"], "result": value}

        if method == "SendStreamingMessage":
            assert req.headers["A2A-Version"] == "1.0"
            initial = result({"task": _task("WORKING")})
            return httpx.Response(200, text=f"data: {json.dumps(initial)}\n\n",
                                  headers={"content-type": "text/event-stream"})
        if method == "GetTask":
            # First repair reconnects to an active task. A second sees the final snapshot.
            task = _task("WORKING") if calls.count("GetTask") == 1 else _task("COMPLETED", [ART])
            return httpx.Response(200, json=result(task))
        assert method == "SubscribeToTask"
        # Interrupted again after a replayed snapshot, before the artifact/terminal frames.
        current = result({"task": _task("WORKING")})
        return httpx.Response(200, text=f"data: {json.dumps(current)}\n\n",
                              headers={"content-type": "text/event-stream"})

    bus = Bus(Store(str(tmp_path / "amsg.db")), router=RouterConfig(verify=False))
    with TestClient(create_app(bus, observer_token="test-obs", tick_seconds=0)) as local:
        caller = Client(http=local, token="test-obs")
        caller.register("caller", [])
        messenger = Client(http=local, token="test-obs")
        messenger.register("proxy", ["research"], a2a_url=PEER)
        request = caller.request("research", {"topic": "fixture"})
        delivery = {"envelope": request}
        remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
        remote.card()
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)  # Local redelivery/restart.

        assert calls == ["SendStreamingMessage", "GetTask", "SubscribeToTask", "GetTask"]
        assert messenger.thread(request["thread_id"])["state"] == "done"
        history = [d["envelope"] for d in messenger.messages(request["thread_id"])]
        own = [m for m in history if m["sender"] == messenger.me()["id"]]
        tags = [m["payload"]["_a2a"] for m in own if "_a2a" in m["payload"]]
        assert sum(t["kind"] == "task_artifact" for t in tags) == 1
        assert [t["a2a_state"] for t in tags if t.get("evidence") == "lookup-confirmed"] == ["completed"]
        assert [m["text"] for m in own if m["intent"] == "result"] == ["fixture answer"]


def test_parser_rejects_mismatched_id_and_ignores_partial_event():
    encoded = json.dumps({"jsonrpc": "2.0", "id": "other", "result": {"task": _task("WORKING")}})
    assert not list(frames([f"data: {encoded}"], "r1"))
    with pytest.raises(ValueError, match="unexpected"):
        list(frames([f"data: {encoded}", ""], "r1"))


def _sse(req, updates):
    request_id = json.loads(req.content)["id"]
    text = "".join(f"data: {json.dumps({'jsonrpc': '2.0', 'id': request_id, 'result': update})}\n\n"
                   for update in updates)
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


def _setup_proxy(local, peer):
    caller = Client(http=local, token="test-obs")
    caller.register("caller", [])
    messenger = Client(http=local, token="test-obs")
    messenger.register("proxy", ["research"], a2a_url=PEER)
    request = caller.request("research", {"topic": "fixture"})
    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
    remote.card()
    return messenger, remote, {"envelope": request}


def test_legacy_stream_resubscribes_and_assembles_artifact_parts(tmp_path):
    calls = []
    first = {"kind": "text", "text": "first"}
    second = {"kind": "text", "text": "second"}
    task = {"id": "legacy-task", "kind": "task", "status": {"state": "working"}}

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json={"protocolVersion": "0.3.0", "capabilities": {"streaming": True}})
        body = json.loads(req.content)
        method = body["method"]
        calls.append(method)
        assert "A2A-Version" not in req.headers
        if method == "message/stream":
            msg = body["params"]["message"]
            assert msg["kind"] == "message" and msg["role"] == "user" and msg["parts"][0]["kind"] == "data"
            return _sse(req, [task])
        assert body["params"]["id"] == "legacy-task"
        if method == "tasks/get":
            done = "tasks/resubscribe" in calls
            # A legacy final task snapshot may omit artifact lists; preserve completed live artifacts.
            value = {**task, "status": {"state": "completed"}} if done else task
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": value})
        assert method == "tasks/resubscribe"
        return _sse(req, [
            task,
            {"taskId": "legacy-task",
             "artifact": {"artifactId": "answer", "parts": [first]}, "append": False, "lastChunk": False},
            {"taskId": "legacy-task",
             "artifact": {"artifactId": "answer", "parts": [second]}, "append": True, "lastChunk": True},
            {"kind": "status-update", "taskId": "legacy-task", "status": {"state": "completed"}, "final": True},
        ])

    bus = Bus(Store(str(tmp_path / "amsg.db")), router=RouterConfig(verify=False))
    with TestClient(create_app(bus, observer_token="test-obs", tick_seconds=0)) as local:
        messenger, remote, delivery = _setup_proxy(local, peer)
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        thread = delivery["envelope"]["thread_id"]
        assert calls == ["message/stream", "tasks/get", "tasks/resubscribe", "tasks/get"]
        assert messenger.thread(thread)["state"] == "done"
        history = [d["envelope"] for d in messenger.messages(thread)]
        assert [m["text"] for m in history if m["intent"] == "result"] == ["first\nsecond"]
        assert sum(m["payload"].get("_a2a", {}).get("kind") == "task_artifact" for m in history) == 1


@pytest.mark.parametrize("saved_marker", [False, True])
def test_missing_task_id_requests_review_once_and_never_resends(tmp_path, saved_marker):
    calls = []

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json={"capabilities": {"streaming": True}})
        calls.append(json.loads(req.content)["method"])
        raise httpx.ReadError("fixture disconnected before task identity", request=req)

    bus = Bus(Store(str(tmp_path / "amsg.db")), router=RouterConfig(verify=False))
    with TestClient(create_app(bus, observer_token="test-obs", tick_seconds=0)) as local:
        messenger, remote, delivery = _setup_proxy(local, peer)
        request = delivery["envelope"]
        thread = request["thread_id"]
        if saved_marker:
            messenger.claim(thread)
            messenger.set_state(thread, "working")
            messenger.reply(request, "inform", {"_a2a": {"kind": "dispatching"}})
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        assert messenger.thread(thread)["state"] == "waiting_human"
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        resp = local.post(f"/v1/observe/threads/{thread}/messages", json={"text": "Investigating remote."},
                          headers={"Authorization": "Bearer test-obs"})
        assert resp.status_code == 201 and messenger.thread(thread)["state"] == "working"
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        remote.streaming = False
        A2AProxy(messenger, remote, poll_seconds=0).handle(delivery)
        assert calls == ([] if saved_marker else ["message/stream"])
        history = [d["envelope"] for d in messenger.messages(thread)]
        reviews = [m["payload"]["_a2a"] for m in history if m["intent"] == "ask_human"]
        assert reviews == [{"kind": "dispatch_unconfirmed"}]


def test_stream_requires_exact_media_type():
    def peer(_request):
        return httpx.Response(200, text="data: not-an-event\n\n",
                              headers={"content-type": "text/event-streaming"})
    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
    with pytest.raises(ValueError, match="did not return SSE"):
        list(remote.subscribe("task-1"))


def test_stream_terminal_is_provisional_until_lookup_agrees(tmp_path):
    replies = 0

    def peer(req):
        nonlocal replies
        if req.method == "GET":
            return httpx.Response(200, json={"capabilities": {"streaming": True},
                                            "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]})
        body = json.loads(req.content)
        if body["method"] != "GetTask":
            return _sse(req, [{"task": _task("COMPLETED", [ART])}])
        replies += 1
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                        "result": _task("WORKING") if replies < 3 else _task("FAILED")})

    bus = Bus(Store(str(tmp_path / "amsg.db")), router=RouterConfig(verify=False))
    with TestClient(create_app(bus, observer_token="test-obs", tick_seconds=0)) as local:
        caller = Client(http=local, token="test-obs")
        caller.register("caller", [])
        messenger = Client(http=local, token="test-obs")
        messenger.register("proxy", ["research"], a2a_url=PEER)
        req = caller.request("research", {"topic": "fixture"})
        remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
        remote.card()
        A2AProxy(messenger, remote, poll_seconds=0).handle({"envelope": req})

        assert replies == 3
        assert messenger.thread(req["thread_id"])["state"] == "failed"
        tags = [d["envelope"]["payload"].get("_a2a", {}) for d in messenger.messages(req["thread_id"])]
        assert any(t.get("state") == "completed" and t.get("evidence") == "provisional" for t in tags)
        assert [t["a2a_state"] for t in tags if t.get("evidence") == "lookup-confirmed"] == ["failed"]
