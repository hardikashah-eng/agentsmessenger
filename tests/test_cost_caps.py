"""Hard cost caps: per agent (daily and overall) and for all agents together per day."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, MessengerError, Store, caps
from agentsmessenger.caps import AgentCapsIn, cost_day
from agentsmessenger.guards import GuardConfig, GuardError, NotFound
from agentsmessenger.handoff import HandoffBody
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.planner import PlanIn, Planner
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


def make_bus(verify=False, daily_cap=None, mode="instant"):
    bus = Bus(Store(), router=RouterConfig(verify=verify), market=MarketConfig(explore_rate=0, mode=mode),
              guard_config=GuardConfig(daily_cap_usd=daily_cap))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, caps_=("code.task",), cost=None, vendor="test"):
    a, _ = bus.register(AgentCard(name=name, capabilities=list(caps_), cost_hint_usd=cost, vendor=vendor))
    return a


def ask(bus, user, cap="code.task", task="add(a, b)"):
    return bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability=cap), payload={"task": task})).thread_id


def finish(bus, agent, tid, cost):
    bus.claim(agent, tid)
    bus.send(agent, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}, cost_usd=cost))
    return bus.set_state(agent, tid, ThreadState.done)


def cap(bus, agent, daily=None, total=None):
    return bus.set_agent_caps(agent, AgentCapsIn(daily_usd=daily, total_usd=total))


# ------------------------------------------------------------------ no caps

def test_without_caps_nothing_changes_but_spend_is_counted_per_day():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.02)
    tid = ask(bus, user)
    req = bus.store.thread_messages(tid)[0]
    assert "spend_left_usd" not in (bus.route_for(coder.id, req) or {})
    assert finish(bus, coder, tid, 0.03).state.value == "done"
    st = bus.cap_status(coder)
    assert st["spent_today_usd"] == 0.03 and st["left_usd"] is None and not st["capped"]
    assert bus.caps_overview()["messenger"]["spent_today_usd"] == 0.03


# ---------------------------------------------------------- per-agent daily

def test_a_capped_agent_stops_at_its_daily_limit():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    cap(bus, coder, daily=0.05)
    t1 = ask(bus, user)
    assert bus.get_thread(t1).assigned_to == coder.id
    finish(bus, coder, t1, 0.03)

    t2 = ask(bus, user)
    assert bus.get_thread(t2).assigned_to == coder.id  # $0.02 left, price $0.01
    bus.claim(coder, t2)
    with pytest.raises(GuardError) as e:  # would take it to $0.06: refused, and not counted
        bus.send(coder, EnvelopeIn(thread_id=t2, intent=Intent.result, payload={"code": "x"}, cost_usd=0.03))
    assert e.value.code == "cost_cap_reached" and e.value.status == 402 and "$0.05" in e.value.message
    assert bus.cap_status(coder)["spent_today_usd"] == 0.03 and bus.get_thread(t2).spent_usd == 0
    # A message that costs nothing still goes through, so it can say it stopped.
    bus.send(coder, EnvelopeIn(thread_id=t2, intent=Intent.inform, text="I'm near my cap"))
    # Exactly reaching the cap is allowed; then the agent is capped.
    bus.send(coder, EnvelopeIn(thread_id=t2, intent=Intent.result, payload={"code": "y"}, cost_usd=0.02))
    st = bus.cap_status(coder)
    assert st["capped"] and st["left_usd"] == 0 and st["limited_by"] == "daily"
    assert "daily cost cap of $0.05" in st["reason"]
    with pytest.raises(GuardError):
        bus.send(coder, EnvelopeIn(thread_id=t2, intent=Intent.result, payload={"code": "z"}, cost_usd=0.0001))

    t3 = ask(bus, user)  # new work goes to the other agent
    assert bus.get_thread(t3).assigned_to == backup.id
    with pytest.raises(GuardError) as e:
        bus.claim(coder, t3)
    assert e.value.code == "cost_cap_reached"


def test_router_skips_an_agent_whose_price_is_more_than_it_has_left():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.02)
    pricey = add(bus, "pricey", cost=0.5)
    cap(bus, coder, daily=0.03)
    finish(bus, coder, ask(bus, user), 0.02)  # $0.01 left, price $0.02
    assert not bus.cap_status(coder)["capped"]
    assert not bus.can_take_work(coder, 0.02) and bus.can_take_work(coder, 0.01) and bus.can_take_work(coder)
    assert bus.get_thread(ask(bus, user)).assigned_to == pricey.id


def test_reaching_the_cap_hands_unclaimed_work_to_the_next_agent_at_once():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    cap(bus, coder, daily=0.04)
    t1, t2 = ask(bus, user), ask(bus, user)
    assert {bus.get_thread(t).assigned_to for t in (t1, t2)} == {coder.id}
    finish(bus, coder, t1, 0.04)  # now capped: t2 moves without waiting for the claim timeout
    t = bus.get_thread(t2)
    assert t.assigned_to == backup.id and t.state.value == "open"
    assert "daily cost cap" in t.routing["last_reason"]


def test_a_capped_agent_claiming_its_own_assignment_moves_it_on():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    tid = ask(bus, user)
    assert bus.get_thread(tid).assigned_to == coder.id
    cap(bus, coder, daily=0.0)  # the owner caps it at nothing: queued work moves on
    assert bus.get_thread(tid).assigned_to == backup.id
    t2 = ask(bus, user)
    assert bus.get_thread(t2).assigned_to == backup.id
    with pytest.raises(GuardError):
        bus.claim(coder, t2)


def test_lowering_a_cap_below_todays_spend_releases_assigned_work():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    finish(bus, coder, ask(bus, user), 0.10)
    waiting = ask(bus, user)
    assert bus.get_thread(waiting).assigned_to == coder.id
    st = cap(bus, coder, daily=0.05)
    assert st["capped"] and st["left_usd"] == 0
    assert bus.get_thread(waiting).assigned_to == backup.id


def test_clearing_a_cap_lets_the_agent_work_again():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    cap(bus, coder, daily=0.01)
    finish(bus, coder, ask(bus, user), 0.01)
    assert bus.cap_status(coder)["capped"]
    with pytest.raises(GuardError) as e:
        ask(bus, user)
    assert e.value.code == "cost_cap_reached" and "coder" in e.value.message
    assert cap(bus, coder)["left_usd"] is None
    assert bus.store.get_setting(caps.agent_key(coder.id)) is None
    assert bus.get_thread(ask(bus, user)).assigned_to == coder.id


# ------------------------------------------------------------ days and zones

def test_daily_caps_reset_at_midnight_but_overall_caps_do_not(monkeypatch):
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    cap(bus, coder, daily=0.02, total=0.03)
    day1 = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(caps, "utcnow", lambda: day1)
    finish(bus, coder, ask(bus, user), 0.02)
    assert bus.cap_status(coder)["limited_by"] == "daily" and bus.cap_status(coder)["capped"]
    assert bus.cap_status(coder)["resets_at"] == "2026-12-22T00:00:00+00:00"

    monkeypatch.setattr(caps, "utcnow", lambda: datetime(2026, 12, 22, 0, 1, tzinfo=timezone.utc))
    st = bus.cap_status(coder)
    assert st["spent_today_usd"] == 0 and st["spent_total_usd"] == 0.02
    assert st["left_usd"] == 0.01 and st["limited_by"] == "total" and not st["capped"]
    tid = ask(bus, user)
    bus.claim(coder, tid)
    with pytest.raises(GuardError) as e:
        bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={}, cost_usd=0.02))
    assert "overall cost cap of $0.03" in e.value.message
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={}, cost_usd=0.01))
    st = bus.cap_status(coder)
    assert st["capped"] and st["limited_by"] == "total" and "raise its cap" in st["reason"]


def test_the_day_follows_the_owners_time_zone(monkeypatch):
    late_evening_in_la = datetime(2026, 12, 22, 5, 30, tzinfo=timezone.utc)
    monkeypatch.setenv("AMSG_TIMEZONE", "America/Los_Angeles")
    assert cost_day(late_evening_in_la) == "2026-12-21"
    assert caps.resets_at(late_evening_in_la).isoformat() == "2026-12-22T00:00:00-08:00"
    monkeypatch.setenv("AMSG_TIMEZONE", "Not/AZone")
    assert cost_day(late_evening_in_la) == "2026-12-22"  # unknown zone: UTC
    monkeypatch.delenv("AMSG_TIMEZONE")
    assert cost_day(late_evening_in_la) == "2026-12-22"


# --------------------------------------------------------- whole messenger

def test_messenger_daily_cap_covers_all_agents_together():
    bus, user = make_bus(daily_cap=0.05)
    coder = add(bus, "coder", cost=0.01)
    writer = add(bus, "writer", ("text.write",), cost=0.01)
    assert bus.messenger_cap() == 0.05
    finish(bus, coder, ask(bus, user), 0.03)
    tid = ask(bus, user, "text.write", "write a haiku")
    bus.claim(writer, tid)
    with pytest.raises(GuardError) as e:
        bus.send(writer, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={}, cost_usd=0.03))
    assert "today's spending cap for all agents of $0.05" in e.value.message
    bus.send(writer, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={}, cost_usd=0.02))
    ov = bus.caps_overview()
    assert ov["messenger"]["capped"] and ov["messenger"]["left_usd"] == 0 and {"coder", "writer"} <= set(ov["capped"])
    with pytest.raises(GuardError) as e:
        ask(bus, user)
    assert e.value.code == "cost_cap_reached" and "today's spending cap of $0.05" in e.value.message
    # The owner's setting replaces the server default; null removes the cap.
    bus.set_messenger_cap(None)
    assert bus.messenger_cap() is None and bus.get_thread(ask(bus, user)).assigned_to == coder.id


def test_messenger_cap_leaves_assigned_work_in_place():
    bus, user = make_bus(daily_cap=0.02)
    coder = add(bus, "coder", cost=0.01)
    other = add(bus, "other", cost=0.01)
    t1 = ask(bus, user)
    t2 = ask(bus, user)
    first = bus.store.get_agent(bus.get_thread(t1).assigned_to)
    finish(bus, first, t1, 0.02)
    t = bus.get_thread(t2)
    assert t.assigned_to in (coder.id, other.id) and t.state.value == "open"  # nobody else could take it anyway
    with pytest.raises(GuardError):
        bus.claim(bus.store.get_agent(t.assigned_to), t2)
    assert bus.get_thread(t2).assigned_to == t.assigned_to


def test_no_agent_at_all_is_still_not_found_not_a_cap():
    bus, user = make_bus(daily_cap=0.0)
    with pytest.raises(NotFound):
        ask(bus, user, "pdf.extract")


# ---------------------------------------------------------- reviews, bids, overrides

def test_a_capped_reviewer_is_not_asked_to_review():
    bus, user = make_bus(verify=True)
    coder = add(bus, "coder", cost=0.01, vendor="openai")
    rev1 = add(bus, "rev1", ("code.review",), cost=0.01, vendor="anthropic")
    rev2 = add(bus, "rev2", ("code.review",), cost=0.01, vendor="google")
    cap(bus, rev1, daily=0.0)
    tid = ask(bus, user)
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "x"}, cost_usd=0.01))
    v = bus.get_thread(tid).verification
    assert v["verifier"] == rev2.id and rev1.id not in v["tried"]
    cap(bus, rev2, daily=0.0)
    t2 = ask(bus, user)
    bus.claim(coder, t2)
    bus.send(coder, EnvelopeIn(thread_id=t2, intent=Intent.result, payload={"code": "x"}))
    assert bus.get_thread(t2).verification["verifier"] == "human"  # no reviewer left: the owner checks it


def test_a_capped_agent_cannot_bid_over_what_it_has_left():
    bus, user = make_bus(mode="auction")
    coder = add(bus, "coder", cost=0.01)
    add(bus, "other", cost=0.01)
    tid = ask(bus, user)
    assert coder.id in bus.get_thread(tid).market["invited"]
    cap(bus, coder, daily=0.02)
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coder, tid, 0.05)
    assert e.value.code == "cost_cap_reached"
    assert bus.submit_bid(coder, tid, 0.02)["accepted"]


def test_owner_cannot_assign_or_hand_off_to_a_capped_agent():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    backup = add(bus, "backup", cost=0.05)
    tid = ask(bus, user)
    cap(bus, backup, daily=0.0)
    with pytest.raises(GuardError) as e:
        bus.assign(tid, "backup")
    assert e.value.code == "cost_cap_reached" and e.value.message.startswith("backup reached its daily cost cap")
    bus.claim(coder, tid)
    with pytest.raises(GuardError) as e:
        bus.hand_off(coder, tid, HandoffBody(to="backup", summary="half done"))
    assert e.value.code == "cost_cap_reached"


def test_routed_work_tells_the_agent_what_it_may_still_spend():
    bus, user = make_bus()
    coder = add(bus, "coder", cost=0.01)
    cap(bus, coder, daily=1.0, total=0.25)
    tid = ask(bus, user)
    req = next(m for m in bus.store.thread_messages(tid) if m.intent == Intent.request)
    assert bus.route_for(coder.id, req)["spend_left_usd"] == 0.25


def test_a_plan_step_no_uncapped_agent_can_do_says_why():
    bus, _ = make_bus()
    researcher = add(bus, "researcher", ("research",), cost=0.01)
    add(bus, "writer", ("text.write",), cost=0.01)
    cap(bus, researcher, daily=0.0)
    view = Planner(bus).start(PlanIn(text="1. research agent protocols\n2. draft a tweet about MCP"))
    first, second = view["steps"]
    assert first["state"] == "failed" and "reached a cost cap (researcher)" in first["result"]
    assert second["state"] in ("sent", "running")


# ------------------------------------------------------------------- HTTP

@pytest.fixture
def http_env():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps_=(), cost=None):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps_), cost_hint_usd=cost)
        return c
    return bus, http, agent("user"), agent("coder", ["code.task"], 0.01)


def test_api_sets_and_shows_caps(http_env):
    _, http, _, _ = http_env
    assert http.get("/v1/observe/caps").status_code == 401
    assert http.put("/v1/observe/caps", json={"daily_usd": -1}, headers=H).status_code == 422
    ov = http.put("/v1/observe/caps", json={"daily_usd": 10}, headers=H).json()
    assert ov["messenger"]["daily_usd"] == 10 and ov["time_zone"] == "UTC"
    st = http.put("/v1/observe/agents/coder/caps", json={"daily_usd": 0.5, "total_usd": 2}, headers=H).json()
    assert st["daily_usd"] == 0.5 and st["total_usd"] == 2 and st["left_usd"] == 0.5
    assert http.get("/v1/observe/agents/coder/caps", headers=H).json()["name"] == "coder"
    assert http.get("/v1/observe/agents/nobody/caps", headers=H).status_code == 404
    assert [a["name"] for a in http.get("/v1/observe/caps", headers=H).json()["agents"]] == ["coder", "user"]


def test_api_refuses_a_send_over_the_cap_with_402(http_env):
    _, http, user, coder = http_env
    http.put("/v1/observe/agents/coder/caps", json={"daily_usd": 0.02}, headers=H)
    mine = coder._req("GET", "/v1/me/caps")  # pylint: disable=protected-access  # no SDK helper yet
    assert mine["daily_usd"] == 0.02 and mine["left_usd"] == 0.02
    assert http.get("/v1/me/caps", headers=H).status_code == 401  # the observer isn't an agent
    tid = user.request("code.task", {"task": "add(a, b)"})["thread_id"]
    coder.claim(tid)
    with pytest.raises(MessengerError) as e:
        coder.send("result", thread_id=tid, payload={}, cost_usd=0.05)
    assert e.value.status == 402 and e.value.body["error"] == "cost_cap_reached"
    coder.send("result", thread_id=tid, payload={}, cost_usd=0.02)
    assert coder._req("GET", "/v1/me/caps")["capped"]  # pylint: disable=protected-access


def test_home_shows_a_capped_agent(http_env):
    bus, http, user, coder = http_env
    http.put("/v1/observe/agents/coder/caps", json={"daily_usd": 0.0}, headers=H)
    rec = bus.resolve_agent("coder")
    items = http.get(f"/v1/observe/agents/{rec.id}/check", headers=H).json()["items"]
    assert any("daily cost cap of $0.00" in i["text"] for i in items)
    with pytest.raises(MessengerError) as e:
        user.request("code.task", {"task": "add(a, b)"})
    assert e.value.status == 402 and "coder" in e.value.body["message"]
    assert coder.me()["name"] == "coder"
