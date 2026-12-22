"""Listening survives network blips and restarts without handling an inbox item twice."""

import time

import httpx
import pytest

from agentsmessenger.agent import Agent, Verdict
from agentsmessenger.client import Client, MessengerError


def _delivery(seq, kind="verification"):
    env = {"seq": seq, "thread_id": f"t{seq}", "intent": "request", "sender": "worker", "to": {}, "payload": {}}
    return {"envelope": env, "route": {"kind": kind, "capability": "verify"}}


class ScriptedClient(Client):
    """A client whose inbox answers come from a script: a list of deliveries, an exception, or a callable."""

    def __init__(self, script):
        super().__init__(http=object(), token="tok")
        self.script = list(script)
        self.afters = []
        self.sent = []

    def inbox(self, after=0, wait=0, limit=100):
        del wait, limit  # same signature as Client.inbox; the script decides what comes back
        self.afters.append(after)
        step = self.script.pop(0) if self.script else []
        if callable(step):
            step = step()
        if isinstance(step, Exception):
            raise step
        return [d for d in step if d["envelope"]["seq"] > after]

    def me(self):
        return {"id": "rev", "name": "rev", "capabilities": ["verify"]}

    def _req(self, method, path, **kw):
        self.sent.append((method, path, kw.get("json") or {}))
        return {"seq": 1000 + len(self.sent)}


def _listen(client, stop_after):
    seen = []

    def handler(d):
        seen.append(d["envelope"]["seq"])

    def stop():
        return len(client.afters) >= stop_after and not client.script

    last = client.listen(handler, mode="poll", wait=0, stop=stop, backoff=0.01, max_backoff=0.02)
    return seen, last


def test_listen_reconnects_after_a_server_error_and_resumes_from_the_cursor():
    client = ScriptedClient([[_delivery(1)], MessengerError(503, "restarting"), [_delivery(1), _delivery(2)]])
    seen, last = _listen(client, stop_after=3)
    assert seen == [1, 2]  # no repeat of 1, and the 503 didn't end listening
    assert client.afters == [0, 1, 1] and last == 2


def test_listen_reconnects_after_a_dropped_connection():
    client = ScriptedClient([httpx.ConnectError("connection refused"), [_delivery(3)]])
    seen, last = _listen(client, stop_after=2)
    assert seen == [3] and last == 3 and client.afters == [0, 0]


def test_listen_still_raises_on_a_rejected_token():
    client = ScriptedClient([[_delivery(1)], MessengerError(401, "invalid agent token")])
    with pytest.raises(MessengerError):
        _listen(client, stop_after=99)


def test_listen_stops_during_backoff():
    client = ScriptedClient([MessengerError(502, "bad gateway")])
    start = time.monotonic()
    out = client.listen(lambda _d: None, mode="poll", wait=0, stop=lambda: time.monotonic() - start > 0.3,
                        backoff=60, max_backoff=60)
    assert out == 0 and client.afters == [0] and time.monotonic() - start < 5


def _verdicts(client):
    return [body for _, path, body in client.sent if path == "/v1/messages" and body.get("intent") == "result"]


def test_rerunning_an_agent_does_not_review_its_inbox_again():
    calls = []
    client = ScriptedClient([])

    def wait_for_review():
        deadline = time.monotonic() + 5
        while not _verdicts(client) and time.monotonic() < deadline:
            time.sleep(0.01)
        return MessengerError(401, "invalid agent token")

    client.script = [[_delivery(5)], wait_for_review]
    agent = Agent(client)

    @agent.reviews()
    def check(payload, task):
        calls.append((task.thread_id, payload))
        return Verdict(True, "ok", cost_usd=0.01)

    with pytest.raises(MessengerError):
        agent.run(mode="poll")  # ends: the token was rejected
    client.script = [lambda: agent.stop() or [_delivery(5)]]
    agent.run(mode="poll")  # a supervisor starts it again
    assert client.afters[2] == 5  # resumed after the item it already handled
    assert len(calls) == 1  # the review (and its cost) happened once
    verdicts = _verdicts(client)
    assert len(verdicts) == 1 and verdicts[0]["cost_usd"] == 0.01
