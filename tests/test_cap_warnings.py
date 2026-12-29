"""Cost cap warnings: at 80% of a daily cap the owner gets one decision a day: raise, hold, or stop for today."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store, caps, home
from agentsmessenger.cap_warnings import parse_choice, raise_amount
from agentsmessenger.caps import ALL, AgentCapsIn
from agentsmessenger.guards import GuardConfig, GuardError
from agentsmessenger.home import Home
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
DAY1 = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 12, 22, 0, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.delenv("AMSG_TIMEZONE", raising=False)
    monkeypatch.setattr(caps, "utcnow", lambda: DAY1)
    monkeypatch.setattr(home, "utcnow", lambda: DAY1)  # the home check passes its own clock to cap_status


def make_bus(daily_cap=None, warn_at=0.8, step=0.5):
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0),
              guard_config=GuardConfig(daily_cap_usd=daily_cap, cap_warn_at=warn_at, cap_raise_step=step))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, cost=None):
    a, _ = bus.register(AgentCard(name=name, capabilities=["code.task"], cost_hint_usd=cost, vendor="test"))
    return a


def cap(bus, agent, daily=None, total=None):
    return bus.set_agent_caps(agent, AgentCapsIn(daily_usd=daily, total_usd=total))


def spend(bus, agent, cost):
    """The agent reports spend on a message of its own (a new thread to the user)."""
    return bus.send(agent, EnvelopeIn(intent=Intent.inform, to=Address(agent="user"), text=f"used {cost}", cost_usd=cost))


def ask(bus, user, task="add(a, b)"):
    return bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": task})).thread_id


def warnings(bus):
    return [t for t in bus.store.list_threads(200) if t.blackboard.get("cap_warning")]


def question(bus, tid):
    return [m for m in bus.store.thread_messages(tid) if m.intent == Intent.ask_human][-1]


def answer(bus, tid, text, **payload):
    return bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text=text, payload=payload))


# -------------------------------------------------------------- raising one

def test_crossing_80_percent_raises_exactly_one_owner_decision():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.5)
    assert not warnings(bus)
    spend(bus, coder, 0.3)  # $0.80: 80%
    [t] = warnings(bus)
    assert t.state == ThreadState.waiting_human and t.creator == "system"
    q = question(bus, t.id)
    labels = [o["label"] for o in q.payload["options"]]
    assert labels == ["Raise to $1.50", "Hold new work", "Stop for today"]
    assert q.payload["event"] == "cost_cap_warning" and q.payload["agent"] == coder.id
    assert "coder has spent $0.80 of its daily cost cap ($1.00, 80%)" in q.text
    # It is an ordinary owner decision: it waits on the home page like any agent's question.
    waiting = Home(bus).summary()["waiting_on_you"]
    assert [w["id"] for w in waiting] == [t.id] and waiting[0]["type"] == "question"
    assert waiting[0]["status"].startswith("Near a daily cost cap") and "Hold new work" in waiting[0]["question"]
    # More spend the same day doesn't ask again.
    spend(bus, coder, 0.1)
    spend(bus, coder, 0.05)
    assert len(warnings(bus)) == 1
    assert bus.cap_warning(coder.id)["status"] == "open"


def test_below_the_threshold_there_is_no_warning():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.79)
    assert not warnings(bus) and bus.cap_warning(coder.id) is None
    assert bus.caps_overview()["warnings"] == []


def test_the_threshold_is_configurable_and_can_be_off():
    bus, _ = make_bus(warn_at=0.5)
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.5)
    assert len(warnings(bus)) == 1
    bus, _ = make_bus(warn_at=None)
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 1.0)
    assert not warnings(bus) and bus.cap_status(coder)["capped"]


def test_agents_with_no_cap_are_never_warned():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    other = add(bus, "other")
    cap(bus, other, total=1.0)  # an overall cap only: no daily cap to warn about
    spend(bus, coder, 3.0)
    spend(bus, other, 0.9)
    assert not warnings(bus)


def test_a_spend_that_goes_straight_to_the_cap_says_so_and_offers_no_hold():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 1.0)
    [t] = warnings(bus)
    q = question(bus, t.id)
    assert "coder has reached its daily cost cap of $1.00" in q.text
    assert [o["action"] for o in q.payload["options"]] == ["raise", "stop"]
    answer(bus, t.id, "hold")  # not on offer: asked again, nothing changes
    t = bus.get_thread(t.id)
    assert t.state == ThreadState.waiting_human and "already at its cap" in question(bus, t.id).text
    assert bus.cap_warning(coder.id)["status"] == "open"


def test_an_agent_already_over_its_cap_is_not_warned_by_the_owner_lowering_it():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    spend(bus, coder, 0.9)
    cap(bus, coder, daily=0.5)  # the owner did this; it isn't news to them
    assert not warnings(bus) and bus.cap_status(coder)["capped"]


# ---------------------------------------------------------------- answers

def test_raise_applies_through_the_caps_settings():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    cap(bus, coder, daily=1.0, total=50.0)
    spend(bus, coder, 1.0)
    [t] = warnings(bus)
    assert bus.cap_status(coder)["capped"]
    answer(bus, t.id, "Raise to $1.50")
    assert bus.agent_caps(coder.id) == {"daily_usd": 1.5, "total_usd": 50.0}  # the overall cap is kept
    t = bus.get_thread(t.id)
    assert t.state == ThreadState.done
    last = bus.store.thread_messages(t.id)[-1]
    assert last.payload["event"] == "cost_cap_decision" and "Raised coder's daily cap to $1.50" in last.text
    assert bus.cap_warning(coder.id)["status"] == "raised" and bus.cap_warning(coder.id)["raised_to_usd"] == 1.5
    assert bus.get_thread(ask(bus, user)).assigned_to == coder.id
    # One decision a day: crossing 80% of the new cap doesn't ask again today.
    spend(bus, coder, 0.3)
    assert len(warnings(bus)) == 1


def test_raise_to_an_amount_the_owner_names():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=2.0)
    spend(bus, coder, 1.7)
    [t] = warnings(bus)
    answer(bus, t.id, "raise to $1")  # not a raise: asked again
    assert bus.get_thread(t.id).state == ThreadState.waiting_human and bus.agent_caps(coder.id)["daily_usd"] == 2.0
    assert "name an amount above today's $2.00" in question(bus, t.id).text
    answer(bus, t.id, "sure, make it $5")
    assert bus.agent_caps(coder.id)["daily_usd"] == 5.0 and bus.get_thread(t.id).state == ThreadState.done


def test_hold_stops_new_work_but_lets_work_in_progress_finish():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    cap(bus, coder, daily=1.0)
    busy, queued = ask(bus, user), ask(bus, user)
    assert {bus.get_thread(x).assigned_to for x in (busy, queued)} == {coder.id}
    bus.claim(coder, busy)
    spend(bus, coder, 0.85)
    [t] = warnings(bus)
    answer(bus, t.id, "Hold new work")
    st = bus.cap_status(coder)
    assert st["held"] and not st["capped"] and "on hold at your request" in st["reason"]
    assert bus.cap_warning(coder.id)["status"] == "held" and bus.get_thread(t.id).state == ThreadState.done
    # Work it hadn't claimed moves on now; new work goes elsewhere; it can't claim.
    assert bus.get_thread(queued).assigned_to == backup.id
    assert bus.get_thread(ask(bus, user)).assigned_to == backup.id
    with pytest.raises(GuardError):
        bus.claim(coder, queued)
    assert not bus.can_take_work(coder)
    # What it already claimed keeps going, cost and all.
    bus.send(coder, EnvelopeIn(thread_id=busy, intent=Intent.result, payload={"code": "ok"}, cost_usd=0.1))
    assert bus.set_state(coder, busy, ThreadState.done).state == ThreadState.done
    assert any(i["text"].startswith("coder is on hold") for i in Home(bus).check(coder)["items"])
    # The owner acts (saves its caps): the hold ends.
    cap(bus, coder, daily=1.0)
    assert not bus.cap_status(coder)["held"] and bus.cap_warning(coder.id)["status"] == "released"
    assert bus.can_take_work(coder)


def test_stop_for_today_is_the_same_as_reaching_the_cap_now():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    cap(bus, coder, daily=1.0)
    busy, queued = ask(bus, user), ask(bus, user)
    bus.claim(coder, busy)
    spend(bus, coder, 0.8)
    [t] = warnings(bus)
    answer(bus, t.id, "stop")
    st = bus.cap_status(coder)
    assert st["capped"] and st["stopped"] and st["left_usd"] == 0 and st["limited_by"] == "stopped"
    assert bus.get_thread(queued).assigned_to == backup.id
    with pytest.raises(GuardError) as e:
        bus.send(coder, EnvelopeIn(thread_id=busy, intent=Intent.result, payload={}, cost_usd=0.01))
    assert e.value.code == "cost_cap_reached" and e.value.status == 402 and "stopped for today" in e.value.message
    bus.send(coder, EnvelopeIn(thread_id=busy, intent=Intent.error, text="stopped by the owner"))  # free: goes through
    # Raising the cap in Settings is acting on it: the stop ends.
    cap(bus, coder, daily=3.0)
    assert not bus.cap_status(coder)["capped"] and bus.cap_warning(coder.id)["status"] == "released"


def test_a_button_answer_from_another_surface_counts():
    """Slack and other surfaces send the option's index and label, as an answer on the home page would."""
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.9)
    [t] = warnings(bus)
    answer(bus, t.id, "Hold new work", answer="Hold new work", option=1, via="slack")
    assert bus.cap_status(coder)["held"]


def test_an_unclear_answer_asks_again_without_looking_like_a_loop():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.9)
    [t] = warnings(bus)
    for _ in range(4):
        answer(bus, t.id, "hmm, not sure")
        assert bus.get_thread(t.id).state == ThreadState.waiting_human
    assert "couldn't tell which you meant" in question(bus, t.id).text
    answer(bus, t.id, "Stop for today")
    assert bus.cap_status(coder)["stopped"]
    with pytest.raises(GuardError) as e:  # a settled warning can't be answered again
        answer(bus, t.id, "raise")
    assert e.value.code == "thread_closed"


# ------------------------------------------------------- closing on its own

def test_the_day_resetting_closes_an_open_warning_and_ends_a_hold(monkeypatch):
    bus, _ = make_bus()
    coder = add(bus, "coder")
    held = add(bus, "held")
    cap(bus, coder, daily=1.0)
    cap(bus, held, daily=1.0)
    spend(bus, coder, 0.9)
    spend(bus, held, 0.9)
    open_t = bus.cap_warning(coder.id)["thread_id"]
    answer(bus, bus.cap_warning(held.id)["thread_id"], "hold")
    assert bus.cap_status(held)["held"]
    monkeypatch.setattr(caps, "utcnow", lambda: DAY2)
    assert not bus.cap_status(held)["held"]  # a hold is for the day it was chosen
    bus.tick()
    t = bus.get_thread(open_t)
    assert t.state == ThreadState.done and "daily caps reset" in bus.store.thread_messages(open_t)[-1].text
    assert not Home(bus).summary()["waiting_on_you"]
    assert bus.store.get_setting("cost_cap:warning:agent:" + coder.id) is None
    spend(bus, coder, 0.85)  # a new day: a new warning
    assert len(warnings(bus)) == 3 and bus.cap_warning(coder.id)["day"] == "2026-12-22"


def test_changing_or_removing_the_cap_elsewhere_closes_it():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    other = add(bus, "other")
    cap(bus, coder, daily=1.0)
    cap(bus, other, daily=1.0)
    spend(bus, coder, 0.9)
    spend(bus, other, 0.9)
    cap(bus, coder, daily=4.0)   # raised in Settings
    cap(bus, other)              # removed
    for a in (coder, other):
        rec = bus.cap_warning(a.id)
        assert rec["status"] == "closed" and bus.get_thread(rec["thread_id"]).state == ThreadState.done
    assert "You changed the cap in Settings" in bus.store.thread_messages(rec["thread_id"])[-1].text


# ------------------------------------------------------------- all agents

def test_the_all_agents_cap_warns_once_and_hold_and_raise_apply_to_everyone():
    bus, user = make_bus(daily_cap=1.0)
    coder = add(bus, "coder", cost=0.01)
    writer = add(bus, "writer", cost=0.01)
    spend(bus, coder, 0.5)
    spend(bus, writer, 0.3)
    [t] = warnings(bus)
    q = question(bus, t.id)
    assert q.payload["scope"] == "messenger" and q.payload["agent"] is None
    assert "Your agents have spent $0.80 of today's cost cap for all agents" in q.text
    spend(bus, writer, 0.1)
    assert len(warnings(bus)) == 1
    answer(bus, t.id, "Hold new work")
    assert bus.cap_status(coder)["held"] and bus.cap_status(writer)["held_by"] == "messenger"
    assert bus.caps_overview()["messenger"]["held"]
    with pytest.raises(GuardError) as e:
        ask(bus, user)
    assert e.value.code == "cost_cap_reached" and "all agents on hold" in e.value.message
    bus.set_messenger_cap(2.0)  # the owner acts: the hold ends
    assert not bus.cap_status(coder)["held"] and bus.cap_warning(ALL)["status"] == "released"
    assert bus.get_thread(ask(bus, user)).assigned_to in (coder.id, writer.id)


def test_the_all_agents_warning_raise_and_stop():
    bus, user = make_bus(daily_cap=1.0)
    coder = add(bus, "coder", cost=0.01)
    spend(bus, coder, 0.9)
    answer(bus, bus.cap_warning(ALL)["thread_id"], "Raise to $1.50")
    assert bus.messenger_cap() == 1.5 and bus.cap_warning(ALL)["status"] == "raised"

    bus, user = make_bus(daily_cap=1.0)
    coder = add(bus, "coder", cost=0.01)
    spend(bus, coder, 0.9)
    answer(bus, bus.cap_warning(ALL)["thread_id"], "Stop for today")
    st = bus.cap_status(coder)
    assert st["capped"] and st["stopped"] and "stopped all agents" in st["reason"]
    assert bus.caps_overview()["messenger"]["capped"]
    with pytest.raises(GuardError) as e:
        spend(bus, coder, 0.01)
    assert e.value.code == "cost_cap_reached"
    with pytest.raises(GuardError) as e:
        ask(bus, user)
    assert "You stopped all agents for today" in e.value.message


def test_an_agent_cap_and_the_all_agents_cap_warn_separately():
    bus, _ = make_bus(daily_cap=1.0)
    coder = add(bus, "coder")
    cap(bus, coder, daily=0.5)
    spend(bus, coder, 0.45)
    assert [r["subject"] for r in bus.caps_overview()["warnings"]] == [coder.id]
    other = add(bus, "other")
    spend(bus, other, 0.4)
    assert sorted(r["subject"] for r in bus.caps_overview()["warnings"]) == sorted([coder.id, ALL])


# ------------------------------------------------------------------ helpers

def test_raise_amounts_and_parsing():
    assert raise_amount(1.0, 0.5) == 1.5 and raise_amount(0.01, 0.5) == 0.02 and raise_amount(2.0, 1.0) == 4.0
    choices = [{"label": "Raise to $1.50", "action": "raise", "daily_usd": 1.5},
               {"label": "Hold new work", "action": "hold"}, {"label": "Stop for today", "action": "stop"}]
    assert parse_choice("Raise to $1.50", choices) == ("raise", 1.5)
    assert parse_choice("raise", choices) == ("raise", 1.5)
    assert parse_choice("raise it to 7.25", choices) == ("raise", 7.25)
    assert parse_choice("please pause it", choices) == ("hold", None)
    assert parse_choice("STOP", choices) == ("stop", None)
    assert parse_choice("anything", choices, option=2) == ("stop", None)
    assert parse_choice("what?", choices) is None


# --------------------------------------------------------------------- HTTP

def test_answering_on_the_home_page_applies_it():
    bus, _ = make_bus()
    coder = add(bus, "coder")
    cap(bus, coder, daily=1.0)
    spend(bus, coder, 0.9)
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    [w] = http.get("/v1/observe/home", headers=H).json()["waiting_on_you"]
    assert "Raise to $1.50" in w["question"]
    r = http.post(f"/v1/observe/threads/{w['id']}/messages", json={"text": "Raise to $1.50"}, headers=H)
    assert r.status_code == 201
    st = http.get(f"/v1/observe/agents/{coder.id}/caps", headers=H).json()
    assert st["daily_usd"] == 1.5 and not st["held"]
    assert http.get("/v1/observe/caps", headers=H).json()["warnings"][0]["status"] == "raised"
