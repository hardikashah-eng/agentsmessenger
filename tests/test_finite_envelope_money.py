"""Envelope costs and budgets must be finite: JSON's Infinity used to break threads and cost caps."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agentsmessenger import Bus, Client, Store
from agentsmessenger.caps import ALL, cost_day
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.plain_ask import understand
from agentsmessenger.request_errors import json_safe
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"


def make_bus(store=None):
    bus = Bus(store or Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    return bus, user, coder


def raw(**fields):
    """An envelope as the HTTP API parses it: JSON text, where Infinity and NaN are allowed literals."""
    body = {"intent": "request", "to": {"agent": "coder"}, "text": "add(a, b)"}
    return json.dumps({**body, **fields})


@pytest.mark.parametrize("field", ["cost_usd", "budget_usd"])
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_envelopes_refuse_non_finite_costs_and_budgets(field, value):
    with pytest.raises(ValidationError):
        EnvelopeIn.model_validate_json(raw(**{field: value}))
    with pytest.raises(ValidationError):
        EnvelopeIn(intent=Intent.request, to=Address(agent="coder"), **{field: value})


def test_finite_costs_and_budgets_still_go_through():
    bus, user, _ = make_bus()
    sent = bus.send(user, EnvelopeIn.model_validate_json(raw(cost_usd=0.25, budget_usd=2)))
    t = bus.get_thread(sent.thread_id)
    assert (t.spent_usd, t.budget_usd) == (0.25, 2)
    assert bus.cap_status(user)["spent_today_usd"] == 0.25


def test_an_infinite_cost_can_no_longer_break_thread_lists_or_caps():
    bus, user, coder = make_bus()
    bus.send(user, EnvelopeIn.model_validate_json(raw(cost_usd=0.1)))
    with pytest.raises(ValidationError):
        bus.send(user, EnvelopeIn.model_validate_json(raw(cost_usd=float("inf"))))
    assert [t.spent_usd for t in bus.store.list_threads()] == [0.1]
    bus.set_messenger_cap(5.0)
    assert not bus.cap_status(user)["capped"] and not bus.cap_status(coder)["capped"]


def test_a_plain_ask_with_an_endless_budget_has_no_budget():
    got = understand("add two numbers for under $" + "9" * 400, [])
    assert got["budget_usd"] is None
    assert understand("add two numbers for under $3", [])["budget_usd"] == 3


# ------------------------------------------------------- data saved before the fix

def _poison(store, thread_id, seq, agent_id):
    """What an infinite cost left behind: the message says Infinity, the thread's spend is null, and the
    sender's daily, all-agents and overall spend are infinite."""
    db = store._db  # pylint: disable=protected-access  # rewriting rows the way the old code saved them
    data = json.loads(db.execute("SELECT data FROM messages WHERE seq=?", (seq,)).fetchone()[0])
    data.update(cost_usd=float("inf"), budget_usd=float("inf"))
    with db:
        db.execute("UPDATE messages SET data=? WHERE seq=?", (json.dumps(data), seq))
        db.execute("UPDATE threads SET data=json_set(data, '$.spent_usd', json('null')) WHERE id=?", (thread_id,))
        db.execute("UPDATE spend_daily SET cost_usd=9e999 WHERE account IN (?, ?)", (agent_id, ALL))
        db.execute("UPDATE agent_stats SET cost_usd=9e999 WHERE agent_id=?", (agent_id,))


def test_reopening_the_store_repairs_spend_an_infinite_cost_poisoned(tmp_path):
    path = str(tmp_path / "amsg.db")
    bus, user, coder = make_bus(Store(path))
    first = bus.send(user, EnvelopeIn.model_validate_json(raw(cost_usd=0.25)))
    bad = bus.send(user, EnvelopeIn(thread_id=first.thread_id, intent=Intent.inform, text="more", cost_usd=0.5))
    other = bus.send(coder, EnvelopeIn(intent=Intent.inform, to=Address(agent="user"), text="hi", cost_usd=0.125))
    _poison(bus.store, first.thread_id, bad.seq, user.id)

    store = Store(path)
    t = store.get_thread(first.thread_id)
    assert t.spent_usd == 0.25 and len(store.list_threads()) == 2
    assert [m.cost_usd for m in store.thread_messages(first.thread_id)] == [0.25, 0.0]
    assert store.get_message(bad.seq).budget_usd is None
    day = cost_day()
    assert store.spent_on(user.id, day) == 0.25 and store.spent_on(ALL, day) == 0.375
    assert store.stats(user.id)["cost_usd"] == 0.25 and store.stats(coder.id)["cost_usd"] == 0.125

    again = Bus(store)
    again.set_messenger_cap(1.0)
    st = again.cap_status(again.store.get_agent(user.id))
    assert not st["capped"] and st["left_usd"] == 0.625
    assert store.get_thread(other.thread_id).spent_usd == 0.125
    assert store.repair_non_finite_spend() == {"threads": 0, "days": 0, "agents": 0}


def test_a_task_breakdown_gets_its_steps_spend_back(tmp_path):
    path = str(tmp_path / "amsg.db")
    bus, user, _ = make_bus(Store(path))
    step = bus.send(user, EnvelopeIn.model_validate_json(raw(cost_usd=0.75)))
    parent = bus.store.create_thread(subject="plan", creator=user.id, capability=None, budget_usd=None, deadline=None)
    parent.blackboard["plan"] = {"steps": [{"n": 1, "thread_id": step.thread_id}], "merge_thread": None}
    bus.store.save_thread(parent)
    db = bus.store._db  # pylint: disable=protected-access  # the old code saved an infinite spend as null
    with db:
        db.execute("UPDATE threads SET data=json_set(data, '$.spent_usd', json('null')) WHERE id IN (?, ?)",
                   (parent.id, step.thread_id))

    store = Store(path)
    assert store.get_thread(step.thread_id).spent_usd == 0.75
    assert store.get_thread(parent.id).spent_usd == 0.75


# ------------------------------------------------------------------- HTTP

def test_validation_errors_spell_non_finite_inputs_as_strings():
    errors = [{"loc": ("body", "cost_usd"), "input": float("inf"), "ctx": {"ge": 0}},
              {"loc": ("body",), "input": {"cost_usd": float("-inf"), "budget_usd": [float("nan"), 2.5]}}]
    assert json_safe(errors) == [{"loc": ["body", "cost_usd"], "input": "Infinity", "ctx": {"ge": 0}},
                                 {"loc": ["body"], "input": {"cost_usd": "-Infinity", "budget_usd": ["NaN", 2.5]}}]
    json.dumps(json_safe(errors), allow_nan=False)


def test_api_refuses_infinity_with_422_and_keeps_threads_readable():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    Client(http=http, token=OBS).register("coder", ["code.task"])
    user = Client(http=http, token=OBS)
    user.register("user")
    headers = {"Authorization": f"Bearer {user.token}", "Content-Type": "application/json"}
    for field, literal in (("cost_usd", "Infinity"), ("budget_usd", "Infinity"), ("cost_usd", "NaN")):
        body = f'{{"intent": "request", "to": {{"agent": "coder"}}, "{field}": {literal}}}'
        r = http.post("/v1/messages", content=body, headers=headers)
        assert r.status_code == 422, r.text  # was a 500: the default 422 can't write Infinity back
        assert any(d.get("input") == literal for d in r.json()["detail"])
    ok = http.post("/v1/messages", content='{"intent": "request", "to": {"agent": "coder"}, "cost_usd": 0.5}', headers=headers)
    assert ok.status_code == 201
    threads = http.get("/v1/observe/threads", headers={"Authorization": f"Bearer {OBS}"})
    assert threads.status_code == 200 and [t["spent_usd"] for t in threads.json()] == [0.5]
