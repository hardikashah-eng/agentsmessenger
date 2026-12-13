"""Who's doing what: per-agent workload in plain words, and suggestions to move stuck work."""

from datetime import timedelta

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
AUTH = {"Authorization": f"Bearer {OBS}"}


def make_env(**router):
    bus = Bus(Store(), router=RouterConfig(**router), market=MarketConfig(explore_rate=0))
    app = create_app(bus, observer_token=OBS, tick_seconds=0)
    http = TestClient(app)

    def agent(name, caps=(), cost=None, connect=True):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor="test", cost_hint_usd=cost)
        if connect:
            c.me()  # the agent has called in at least once
        return c
    return bus, app, http, agent


def rows(app, now=None):
    out = app.state.workload.summary(now)
    return {r["name"]: r for r in out["agents"]}, out["suggestions"]


def test_idle_agents_and_auth():
    _, app, http, agent = make_env()
    agent("coder", ["code.task"])
    by, sugg = rows(app)
    assert by["coder"]["status"] == "Idle" and by["coder"]["why"] == "ready for work"
    assert by["coder"]["headline"] == "Nothing on its plate" and not sugg
    assert http.get("/v1/observe/workload").status_code == 401
    assert http.get("/v1/observe/workload", headers=AUTH).json()["agents"][0]["name"] == "coder"


def test_waiting_work_turns_stuck_and_a_free_agent_is_suggested():
    bus, app, http, agent = make_env(claim_timeout_s=90)
    user = agent("user")
    agent("a-coder", ["code.task"], cost=0.01)
    b = agent("b-coder", ["code.task"], cost=0.02)
    tid = user.request("code.task", {"task": "fix the date bug"})["thread_id"]
    by, sugg = rows(app)
    assert by["a-coder"]["status"] == "Busy" and by["a-coder"]["headline"] == "1 waiting to start"
    assert by["a-coder"]["waiting"][0]["subject"] and "_since" not in by["a-coder"]["waiting"][0]
    assert not sugg
    by, sugg = rows(app, utcnow() + timedelta(seconds=120))
    assert by["a-coder"]["status"] == "Stuck" and by["a-coder"]["why"] == "1 task not picked up in time"
    assert list(by)[0] == "a-coder"  # the agents that need attention come first
    assert sugg == [{"thread_id": tid, "subject": sugg[0]["subject"], "from": "a-coder", "to": "b-coder",
                     "why": sugg[0]["why"]}]
    assert "b-coder is free" in sugg[0]["why"]
    # The owner presses Move: the existing assign endpoint does it.
    assert http.post(f"/v1/observe/threads/{tid}/assign", json={"agent": "b-coder"}, headers=AUTH).status_code == 200
    assert bus.get_thread(tid).assigned_to == b.me()["id"]


def test_never_connected_agent_with_work_is_stuck():
    bus, app, _, agent = make_env()
    user = agent("user")
    agent("ghost-coder", ["code.task"], connect=False)
    tid = user.request("code.task", {"task": "x"})["thread_id"]
    assert bus.get_thread(tid).assigned_to == bus.store.get_agent("ghost-coder").id
    by, _ = rows(app)
    assert by["ghost-coder"]["status"] == "Stuck" and by["ghost-coder"]["why"] == "has work but has never connected"


def test_working_reviewing_done_and_usual_time():
    bus, app, _, agent = make_env()
    user = agent("user")
    coder = agent("coder", ["code.task"])
    rev = agent("rev", ["code.review"])
    tid = user.request("code.task", {"task": "add(a, b)"})["thread_id"]
    coder.claim(tid)
    by, _ = rows(app)
    assert by["coder"]["status"] == "Busy" and by["coder"]["headline"] == "1 working"
    req = next(d["envelope"] for d in coder.messages(tid) if d["envelope"]["intent"] == "request")
    coder.reply(req, "result", {"code": "def add(a, b): return a + b"})
    by, _ = rows(app)
    assert by["rev"]["reviewing"] == 1 and by["rev"]["status"] == "Busy" and by["rev"]["headline"] == "1 reviewing"
    review = [d["envelope"] for d in rev.messages(tid) if d["envelope"]["payload"].get("kind") == "verification"][-1]
    rev.review(review, True, "ok")
    assert bus.get_thread(tid).state.value == "done"
    by, _ = rows(app)
    assert by["coder"]["done_24h"] == 1 and by["coder"]["usually"] == "under a minute"
    assert by["coder"]["status"] == "Idle" and by["coder"]["headline"] == "1 done today · usually under a minute"


def test_overloaded_agent_and_questions_for_you():
    bus, app, _, agent = make_env()
    user = agent("user")
    coder = agent("coder", ["code.task"], cost=0.01)
    agent("helper", ["code.task"], cost=0.05)
    tids = [user.request("code.task", {"task": f"job {i}"})["thread_id"] for i in range(4)]
    for t in tids:
        if bus.get_thread(t).assigned_to != coder.me()["id"]:
            bus.assign(t, "coder")
    by, sugg = rows(app)
    assert by["coder"]["status"] == "Overloaded" and by["coder"]["why"] == "4 tasks open"
    assert 1 <= len(sugg) <= 2 and {s["to"] for s in sugg} == {"helper"}  # helper takes at most two
    coder.claim(tids[0])
    req = next(d["envelope"] for d in coder.messages(tids[0]) if d["envelope"]["intent"] == "request")
    coder.reply(req, "ask_human", {}, text="Which Python version?")
    by, _ = rows(app)
    assert by["coder"]["asking_you"] == 1 and "1 asking you" in by["coder"]["headline"]


def test_paused_agent_is_listed_last_and_not_suggested():
    bus, app, _, agent = make_env(claim_timeout_s=90)
    user = agent("user")
    agent("a-coder", ["code.task"], cost=0.01)
    agent("b-coder", ["code.task"], cost=0.02)
    user.request("code.task", {"task": "x"})
    bus.human_pause_agent("b-coder", True)
    by, sugg = rows(app, utcnow() + timedelta(seconds=120))
    assert by["b-coder"]["status"] == "Paused" and list(by)[-1] == "b-coder"
    assert not sugg  # the only other coder is paused
