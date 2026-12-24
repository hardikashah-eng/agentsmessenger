"""A2AProxy.run keeps serving other threads when the messenger fails on one request.

The messenger side is the real Client over an httpx MockTransport, so Client.listen's own loop runs.
"""

import json
import logging

import httpx
import pytest

from agentsmessenger.a2a import A2AProxy
from agentsmessenger.client import Client


def _request(seq, thread_id):
    return {"envelope": {"seq": seq, "thread_id": thread_id, "intent": "request", "sender_kind": "agent",
                         "payload": {}, "text": "hi", "to": {"capability": "remote.echo"}}}


class EchoRemote:
    """A non-streaming A2A peer that finishes every task at once."""

    streaming = False

    def __init__(self):
        self.sent = 0

    def send(self, payload, text, blocking=True, skill=None):  # pylint: disable=unused-argument  # mirrors A2AClient.send
        self.sent += 1
        return {"id": f"task-{self.sent}", "status": {"state": "completed"},
                "artifacts": [{"parts": [{"kind": "text", "text": "echo"}]}]}

    def get(self, task_id):
        raise AssertionError(f"a completed task is not polled: {task_id}")


class Messenger:
    """Serves two requests on one stream; reading thread `a` fails the way `fail` says."""

    def __init__(self, fail, deliveries=None):
        self.fail = fail
        self.deliveries = deliveries or [_request(1, "a"), _request(2, "b")]
        self.streams = 0
        self.posted = []

    def __call__(self, req):
        path = req.url.path
        if path == "/v1/stream":
            self.streams += 1
            body = "".join(f"event: delivery\ndata: {json.dumps(d)}\n\n" for d in self.deliveries) if self.streams == 1 else ""
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        if path == "/v1/threads/a" and self.fail == "transport":
            raise httpx.ConnectError("messenger restarting", request=req)
        if path == "/v1/threads/a" and self.fail == "503":
            return httpx.Response(503, json={"detail": "unavailable"})
        if req.method == "GET" and path.startswith("/v1/threads/"):
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], "owner": None, "state": "open"})
        if path == "/v1/me":
            return httpx.Response(200, json={"id": "proxy-1", "name": "proxy"})
        if path == "/v1/messages":
            self.posted.append(json.loads(req.content))
        return httpx.Response(200, json={})

    def stop(self):
        return self.streams >= 2


def _proxy(messenger):
    client = Client(token="t", http=httpx.Client(base_url="http://messenger.test", transport=httpx.MockTransport(messenger)))
    return A2AProxy(client, EchoRemote(), poll_seconds=0)


@pytest.mark.parametrize("fail", ["transport", "503"])
def test_messenger_error_on_one_thread_does_not_stop_the_proxy(fail, caplog):
    messenger = Messenger(fail)
    with caplog.at_level(logging.WARNING, logger="agentsmessenger.a2a"):
        _proxy(messenger).run(messenger.stop)
    results = [(m["thread_id"], m["intent"]) for m in messenger.posted]
    assert results == [("b", "result")]  # thread b is still served after thread a's read failed
    assert messenger.streams == 2  # and listen went on to its next stream
    assert any("thread a" in r.getMessage() for r in caplog.records)


def test_other_handler_errors_still_end_the_loop():
    broken = {"envelope": {"seq": 1, "intent": "request", "sender_kind": "agent"}}  # no thread_id: a bug, not an outage
    messenger = Messenger(None, [broken, _request(2, "b")])
    with pytest.raises(KeyError):
        _proxy(messenger).run(messenger.stop)
    assert not messenger.posted
