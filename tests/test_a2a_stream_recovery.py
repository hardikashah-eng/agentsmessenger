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
        assert sum(t.get("state") == "completed" for t in tags) == 1
        assert [m["text"] for m in own if m["intent"] == "result"] == ["fixture answer"]


def test_parser_rejects_mismatched_id_and_ignores_partial_event():
    encoded = json.dumps({"jsonrpc": "2.0", "id": "other", "result": {"task": _task("WORKING")}})
    assert not list(frames([f"data: {encoded}"], "r1"))
    with pytest.raises(ValueError, match="unexpected"):
        list(frames([f"data: {encoded}", ""], "r1"))
