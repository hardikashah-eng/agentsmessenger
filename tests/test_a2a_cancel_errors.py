"""Inbound A2A tasks/cancel on a finished task answers TaskNotCancelableError (-32002), per A2A 0.3.0 section 8.2."""

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store, a2a
from agentsmessenger.guards import GuardError
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
NO_REVIEW = RouterConfig(verify=False)


def _rpc(http, agent, token, method, params):
    return http.post(f"/a2a/{agent}", headers={"Authorization": f"Bearer {token}"},
                     json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).json()


def test_second_cancel_is_task_not_cancelable():
    bus = Bus(Store(), router=NO_REVIEW)
    caller, _ = bus.register(AgentCard(name="a2a-caller"))
    bus.register(AgentCard(name="worker", capabilities=["math.add"]))
    env = EnvelopeIn(intent=Intent.request, to=Address(agent="worker"), payload={"a": 1}, text="add")
    tid = bus.send(caller, env, transport="a2a").thread_id

    first = a2a._tasks_cancel(bus, caller, {"id": tid})  # pylint: disable=protected-access
    assert first["status"]["state"] == "canceled"
    with pytest.raises(GuardError) as err:
        a2a._tasks_cancel(bus, caller, {"id": tid})  # pylint: disable=protected-access
    assert err.value.code == "not_cancelable"
    assert a2a.guard_error_code(err.value) == a2a.TASK_NOT_CANCELABLE == -32002


def test_other_guard_refusals_stay_server_errors():
    assert a2a.guard_error_code(GuardError("rate_limited", "too many messages this minute", 429)) == -32000
    assert a2a.guard_error_code(GuardError("thread_closed", "thread is done")) == -32000


def test_rpc_cancel_on_completed_task_returns_task_not_cancelable():
    http = TestClient(create_app(Bus(Store(), router=NO_REVIEW), observer_token=OBS))
    worker = Client(http=http, token=OBS)
    worker.register("worker", ["math.add"])
    caller = Client(http=http, token=OBS)
    caller.register("a2a-caller", [])

    msg = {"kind": "message", "role": "user", "messageId": "m1", "parts": [{"kind": "data", "data": {"a": 2, "b": 3}}]}
    task = _rpc(http, "worker", caller.token, "message/send", {"message": msg})["result"]
    req = worker.inbox()[0]["envelope"]
    worker.claim(req["thread_id"])
    worker.set_state(req["thread_id"], "working")
    worker.reply(req, "result", {"sum": 5}, text="5")
    worker.set_state(req["thread_id"], "done")

    error = _rpc(http, "worker", caller.token, "tasks/cancel", {"id": task["id"]})["error"]
    assert error["code"] == -32002 and error["data"] == {"code": "not_cancelable"}
    after = _rpc(http, "worker", caller.token, "tasks/get", {"id": task["id"]})["result"]
    assert after["status"]["state"] == "completed"
