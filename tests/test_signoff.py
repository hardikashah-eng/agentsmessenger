"""Owner sign-off: chosen tasks wait for the owner after a reviewer agent approves them."""

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
AUTH = {"Authorization": f"Bearer {OBS}"}


def make_env():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps=(), vendor="test", cost=None):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor=vendor, cost_hint_usd=cost)
        return c
    user = agent("user")
    coder = agent("coder", ["code.task"], vendor="openai", cost=0.02)
    reviewer = agent("rev", ["code.review", "verify"], vendor="anthropic")
    return bus, http, user, coder, reviewer


def work(user, worker, cap="code.task", payload=None):
    tid = user.request(cap, payload or {"task": "add(a, b)"})["thread_id"]
    worker.claim(tid)
    worker.set_state(tid, "working")
    req = next(d["envelope"] for d in worker.messages(tid) if d["envelope"]["intent"] == "request")
    return tid, req


def review_request(reviewer, tid):
    return [d["envelope"] for d in reviewer.messages(tid)
            if d["envelope"]["intent"] == "request" and d["envelope"]["payload"].get("kind") == "verification"][-1]


def submit_and_review(bus, coder, reviewer, tid, req, approve=True):
    coder.reply(req, "result", {"code": "def add(a, b): return a + b"})
    reviewer.review(review_request(reviewer, tid), approve, "looks right" if approve else "wrong")
    return bus.get_thread(tid)


def test_without_signoff_a_reviewer_approval_closes_the_task():
    bus, http, user, coder, reviewer = make_env()
    assert http.get("/v1/observe/signoff", headers=AUTH).json()["kinds"] == []
    tid, req = work(user, coder)
    assert submit_and_review(bus, coder, reviewer, tid, req).state.value == "done"


def test_signoff_holds_an_approved_task_for_the_owner_then_closes_and_pays():
    bus, http, user, coder, reviewer = make_env()
    assert http.put("/v1/observe/signoff", json={"kinds": ["code"]}, headers=AUTH).json()["kinds"] == ["code"]
    tid, req = work(user, coder)
    t = submit_and_review(bus, coder, reviewer, tid, req)
    assert t.state.value == "verifying" and t.verification["verifier"] == "human"
    assert t.verification["signoff"]["state"] == "waiting" and t.verification["signoff"]["reviewer_name"] == "rev"
    assert "paid" not in t.routing and bus.store.stats(coder.me()["id"])["approved"] == 0
    home = http.get("/v1/observe/home", headers=AUTH).json()
    item = next(w for w in home["waiting_on_you"] if w["id"] == tid)
    assert item["type"] == "approve" and item["status"] == "rev approved it; waiting for your sign-off"
    assert "signoff_requested" in [d["envelope"]["payload"].get("event") for d in user.messages(tid)]

    t = http.post(f"/v1/observe/threads/{tid}/verdict", json={"verdict": "approve"}, headers=AUTH).json()
    assert t["state"] == "done" and t["verification"]["signoff"]["state"] == "signed"
    assert not t["verification"].get("overridden_by_human")
    assert bus.get_thread(tid).routing["paid"] == 0.02
    assert bus.store.stats(coder.me()["id"])["approved"] == 1
    assert bus.store.reputation(reviewer.me()["id"], "code", "reviewer")["alpha"] > 1  # credit for agreeing with you


def test_sending_back_returns_it_to_the_worker_and_the_next_result_waits_again():
    bus, http, user, coder, reviewer = make_env()
    http.put("/v1/observe/signoff", json={"kinds": ["*"]}, headers=AUTH)
    tid, req = work(user, coder)
    submit_and_review(bus, coder, reviewer, tid, req)
    t = http.post(f"/v1/observe/threads/{tid}/verdict", json={"verdict": "reject", "notes": "handle floats"},
                  headers=AUTH).json()
    assert t["state"] == "working" and t["verification"]["signoff"]["state"] == "sent_back"
    assert bus.store.reputation(reviewer.me()["id"], "code", "reviewer")["beta"] > 1  # it passed work you rejected
    revision = [d for d in coder.inbox() if (d.get("route") or {}).get("revision")][-1]
    assert revision["route"]["revision"]["feedback"] == "handle floats"
    t = submit_and_review(bus, coder, reviewer, tid, revision["envelope"])
    assert t.state.value == "verifying" and t.verification["signoff"]["state"] == "waiting"


def test_other_types_of_work_close_as_before():
    bus, http, user, _, reviewer = make_env()
    writer = Client(http=http, token=OBS)
    writer.register("writer", ["text.write"], vendor="openai")
    http.put("/v1/observe/signoff", json={"kinds": ["payment"]}, headers=AUTH)
    tid, req = work(user, writer, cap="text.write", payload={"task": "write a haiku"})
    assert submit_and_review(bus, writer, reviewer, tid, req).state.value == "done"


def test_one_task_can_be_switched_on_or_off():
    bus, http, user, coder, reviewer = make_env()
    tid, req = work(user, coder)
    t = http.post(f"/v1/observe/threads/{tid}/signoff", json={"required": True}, headers=AUTH).json()
    assert t["verification"]["signoff_required"] is True
    assert submit_and_review(bus, coder, reviewer, tid, req).state.value == "verifying"
    assert http.post(f"/v1/observe/threads/{tid}/signoff", json={"required": False}, headers=AUTH).status_code == 409

    http.put("/v1/observe/signoff", json={"kinds": ["*"]}, headers=AUTH)
    tid2, req2 = work(user, coder)
    http.post(f"/v1/observe/threads/{tid2}/signoff", json={"required": False}, headers=AUTH)
    assert submit_and_review(bus, coder, reviewer, tid2, req2).state.value == "done"
    assert http.post(f"/v1/observe/threads/{tid2}/signoff", json={"required": None}, headers=AUTH).status_code == 409


def test_bad_types_and_auth_are_refused():
    _, http, *_ = make_env()
    assert http.put("/v1/observe/signoff", json={"kinds": ["cooking"]}, headers=AUTH).status_code == 422
    assert http.get("/v1/observe/signoff").status_code == 401
    got = http.put("/v1/observe/signoff", json={"kinds": [" Payment ", "code", "code"]}, headers=AUTH).json()
    assert got["kinds"] == ["code", "payment"] and "general" in got["choices"]
