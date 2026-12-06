"""Made for non-developers: owner sign-in, connect links, the plain-language home page, connection checks."""
# pylint: disable=redefined-outer-name

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

PW = "correct horse battery"
CSRF = {"X-AMSG": "1"}


def make(path=":memory:", **router):
    return create_app(Bus(Store(path), router=RouterConfig(**router)), tick_seconds=0)


@pytest.fixture
def owner_http():
    """A fresh messenger with the owner signed in (cookie)."""
    app = make(verify=True)
    http = TestClient(app)
    assert http.post("/v1/session/setup", json={"password": PW}).status_code == 200
    return app, http


def test_first_run_setup_sign_in_and_csrf():
    app = make()
    http = TestClient(app)
    assert http.get("/v1/session").json() == {"signed_in": False, "setup_needed": True, "claim_open": True}
    assert http.get("/v1/observe/home").status_code == 401
    assert http.post("/v1/session/setup", json={"password": "short"}).status_code == 422
    r = http.post("/v1/session/setup", json={"password": PW})
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert http.get("/v1/session").json()["signed_in"] is True
    assert http.post("/v1/session/setup", json={"password": "another one"}).status_code == 409

    assert http.get("/v1/observe/home").status_code == 200  # reads work with the cookie alone
    assert http.post("/v1/observe/tasks", json={"text": "write a haiku about tests"}).status_code == 401  # no CSRF header
    nobody = http.post("/v1/observe/tasks", json={"text": "write a haiku about tests"}, headers=CSRF)
    assert nobody.status_code == 409 and "Connect an agent" in nobody.json()["detail"]
    Client(http=TestClient(app), token=app.state.observer_token).register("poet", ["text.write"])
    assert http.post("/v1/observe/tasks", json={"text": "write a haiku about tests"}, headers=CSRF).status_code == 201

    http.post("/v1/session/logout")
    assert http.get("/v1/observe/home").status_code == 401
    assert http.post("/v1/session/login", json={"password": "nope"}).status_code == 401
    assert http.post("/v1/session/login", json={"password": PW}).status_code == 200
    key = http.get("/v1/session/api-key").json()["observer_token"]
    assert key == app.state.observer_token and [a["name"] for a in Client(http=TestClient(app), token=key).find()] == ["poet"]


def test_wrong_passwords_are_throttled():
    http = TestClient(make())
    http.post("/v1/session/setup", json={"password": PW})
    fresh = TestClient(http.app)
    codes = [fresh.post("/v1/session/login", json={"password": "wrong"}).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429


def test_claim_window_and_setup_code(monkeypatch):
    app = make()
    app.state.owner.started -= 31 * 60  # pretend the server has been up for 31 minutes
    http = TestClient(app)
    assert http.get("/v1/session").json()["claim_open"] is False
    assert http.post("/v1/session/setup", json={"password": PW}).status_code == 403
    monkeypatch.setenv("AMSG_SETUP_CODE", "let-me-in-please")
    assert http.post("/v1/session/setup", json={"password": PW, "setup_code": "guess"}).status_code == 403
    assert http.post("/v1/session/setup", json={"password": PW, "setup_code": "let-me-in-please"}).status_code == 200


def test_observer_token_survives_restarts(tmp_path):
    db = str(tmp_path / "m.db")
    first = make(db).state.observer_token
    assert make(db).state.observer_token == first


def test_connect_link_replaces_token_copying(owner_http):
    app, http = owner_http
    res = http.post("/v1/observe/onboard", headers=CSRF, json={"name": "my-muse", "kind": "muse", "skills": ["research"]}).json()
    code = res["pairing"]["code"]
    assert code in res["setup"]["snippet"] and "/v1/pair" in res["setup"]["snippet"]
    assert res["token"] not in res["setup"]["snippet"]

    anon = TestClient(app)
    got = anon.post("/v1/pair", json={"code": code}).json()
    assert got["agent"] == "my-muse" and got["mcp_url"].endswith("/mcp")
    assert Client(http=anon, token=got["token"]).me()["name"] == "my-muse"
    assert anon.post("/v1/pair", json={"code": code}).status_code == 404  # single use
    assert anon.get("/v1/me", headers={"Authorization": f"Bearer {res['token']}"}).status_code == 401  # old token retired

    again = http.post("/v1/observe/agents/my-muse/pair", headers=CSRF).json()
    assert again["code"] != code and again["code"] in again["setup"]["snippet"]


def test_home_summary_in_plain_words(owner_http):
    app, http = owner_http
    obs = app.state.observer_token
    writer = Client(http=TestClient(app), token=obs)
    writer.register("writer", ["text.write"])
    tid = http.post("/v1/observe/tasks", headers=CSRF, json={"text": "Write a short poem about the sea"}).json()["thread_id"]

    home = http.get("/v1/observe/home").json()
    row = next(t for t in home["in_progress"] if t["id"] == tid)
    assert row["status"] == "Waiting for writer to pick it up" and row["from"] == "you"

    writer.claim(tid)
    assert next(t for t in http.get("/v1/observe/home").json()["in_progress"] if t["id"] == tid)["status"] == \
        "writer is working on it"
    writer.send("result", thread_id=tid, payload={"poem": "waves"}, text="Salt and silver waves")
    waiting = http.get("/v1/observe/home").json()["waiting_on_you"]
    assert waiting[0]["type"] == "approve" and waiting[0]["result"] == "Salt and silver waves"

    http.post(f"/v1/observe/threads/{tid}/verdict", headers=CSRF, json={"verdict": "approve"})
    done = http.get("/v1/observe/home").json()["done"]
    assert done[0]["ok"] and done[0]["status"] == "Done by writer"
    card = next(a for a in http.get("/v1/observe/home").json()["agents"] if a["name"] == "writer")
    assert card["connected"] and card["status"] == "ok"


def test_connection_checks_explain_problems(owner_http):
    app, http = owner_http
    http.post("/v1/observe/onboard", headers=CSRF, json={"name": "my-chatgpt", "kind": "dots", "skills": ["research"]})
    check = http.get("/v1/observe/agents/my-chatgpt/check").json()
    assert check["status"] == "problem" and check["items"][0]["text"] == "ChatGPT hasn't signed in yet."

    http.post("/v1/observe/onboard", headers=CSRF, json={"name": "my-muse", "kind": "muse", "skills": ["writing"]})
    muse = http.get("/v1/observe/agents/my-muse/check").json()
    assert muse["status"] == "warn" and "connect link" in muse["items"][0]["text"]

    http.post("/v1/observe/agents/my-muse/pause", headers=CSRF)
    assert http.get("/v1/observe/agents/my-muse/check").json()["items"][0]["text"].startswith("Paused")
    assert app.state.bus.store.get_agent("my-muse").paused


def test_health_warns_about_lost_data(tmp_path, monkeypatch):
    http = TestClient(make())
    http.post("/v1/session/setup", json={"password": PW})
    assert "Nothing is being saved" in http.get("/v1/observe/home").json()["health"][0]["text"]

    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "amsg-production.up.railway.app")
    http = TestClient(make(str(tmp_path / "m.db")))
    http.post("/v1/session/setup", json={"password": PW})
    health = http.get("/v1/observe/home").json()["health"]
    assert [h["text"] for h in health] == ["Your data will be lost the next time the service restarts."]
    meta = http.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == "https://amsg-production.up.railway.app/mcp"  # no AMSG_PUBLIC_URL needed on Railway


def test_signed_in_owner_approves_chatgpt_in_one_click(owner_http):
    _, http = owner_http
    http.post("/v1/observe/onboard", headers=CSRF, json={"name": "family-dot", "kind": "dots", "skills": ["writing"]})
    reg = http.post("/oauth/register", json={"client_name": "ChatGPT", "token_endpoint_auth_method": "none",
                                             "redirect_uris": ["https://chatgpt.com/cb"]}).json()
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": "https://chatgpt.com/cb",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    page = http.get("/oauth/authorize", params=q).text
    assert "signed in to your messenger" in page and 'name=key' not in page
    assert 'value="family-dot"' in page  # the agent just made in "Connect an agent"
    loc = http.post("/oauth/authorize", data={**q, "agent_name": "family-dot", "action": "allow"},
                    follow_redirects=False).headers["location"]
    code = parse_qs(urlsplit(loc).query)["code"][0]
    tok = http.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": reg["client_id"],
                                          "code_verifier": verifier}).json()["access_token"]
    assert Client(http=TestClient(http.app), token=tok).me()["name"] == "family-dot"

    # Someone else's browser (no cookie) needs the password.
    stranger = TestClient(http.app)
    assert "Your messenger password" in stranger.get("/oauth/authorize", params=q).text
    bad = stranger.post("/oauth/authorize", data={**q, "key": "not it", "agent_name": "x", "action": "allow"})
    assert bad.status_code == 400
    ok = stranger.post("/oauth/authorize", data={**q, "key": PW, "agent_name": "family-dot", "action": "allow"},
                       follow_redirects=False)
    assert ok.status_code == 302


def test_pages():
    http = TestClient(make())
    home = http.get("/")
    assert home.status_code == 200 and "Ask your agents" in home.text and home.headers["x-frame-options"] == "DENY"
    assert "advanced view" in http.get("/console").text
    assert http.get("/healthz").json() == {"ok": True}
