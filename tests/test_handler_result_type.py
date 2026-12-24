"""A worker handler that returns something other than a dict, str, Result or None fails with a clear reason.

The server takes a result's payload only as a JSON object. The framework used to post a returned list or
number as is, so the server refused it (422) after the work was done and the task failed with a validation
dump; a falsy one (0, [], False) was posted as an empty result and the thread closed as done."""

import pytest

from agentsmessenger import MessengerError
from agentsmessenger.agent import Agent, Result, Verdict


class FakeClient:
    """Records replies and state changes; refuses a non-object payload the way the server's model does."""

    def __init__(self):
        self.replies = []
        self.states = []

    def claim(self, _thread_id):
        return {}

    def set_state(self, thread_id, state, reason=None):
        self.states.append((thread_id, state, reason))

    def reply(self, envelope, intent, payload=None, **kw):
        payload = payload or {}  # Client.send sends `payload or {}`
        if not isinstance(payload, dict):
            raise MessengerError(422, [{"type": "dict_type", "loc": ["body", "payload"], "msg": "Input should be a valid dictionary"}])
        self.replies.append({"thread_id": envelope["thread_id"], "intent": intent, "payload": payload, **kw})
        return {}


ENVELOPE = {"thread_id": "t1", "seq": 3, "intent": "request", "payload": {"x": 1}}


def run(out):
    client = FakeClient()
    agent = Agent(client)  # type: ignore[arg-type]
    agent._run(lambda _p, _t: out, ENVELOPE)  # pylint: disable=protected-access  # drive one task without a server
    return client


@pytest.mark.parametrize("out, name", [([1, 2], "list"), (42, "int"), (3.5, "float"), (True, "bool"), ((1,), "tuple"),
                                       ([], "list"), (0, "int"), (False, "bool"), (Verdict(True), "Verdict")])
def test_non_object_return_fails_with_a_clear_reason(out, name):
    client = run(out)
    assert [r["intent"] for r in client.replies] == ["error"]
    reason = client.replies[0]["payload"]["error"]
    assert reason.startswith(f"TypeError: handler returned {name};")
    assert "422" not in reason and "wrap it" in reason
    assert client.states[-1][:2] == ("t1", "failed") and client.states[-1][2] == reason[:200]


def test_result_with_non_object_payload_fails_with_a_clear_reason():
    client = run(Result(payload=["a", "b"], text="two items"))  # type: ignore[arg-type]
    reason = client.replies[0]["payload"]["error"]
    assert reason.startswith("TypeError: handler returned a Result whose payload is list;")
    assert client.states[-1][1] == "failed"


@pytest.mark.parametrize("out, payload, text", [({"total": 3}, {"total": 3}, None), ("all good", {}, "all good"),
                                                (None, {}, None), ({}, {}, None), ("", {}, ""),
                                                (Result({"code": "ok"}, text="done"), {"code": "ok"}, "done"),
                                                (Result(), {}, None)])
def test_documented_returns_still_post_a_result(out, payload, text):
    client = run(out)
    assert [(r["intent"], r["payload"], r["text"]) for r in client.replies] == [("result", payload, text)]
    assert client.states[-1] == ("t1", "done", None)
