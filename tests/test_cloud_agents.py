"""Cloud agents (Muse, Dots, any remote MCP client): check-in, pickup windows, /mcp over HTTP, OAuth."""
# pylint: disable=redefined-outer-name,import-outside-toplevel

import asyncio
import base64
import hashlib
import json
import socket
import threading
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.models import utcnow
from agentsmessenger.onboard import card, setup
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"


@pytest.fixture
def world():
    app = create_app(Bus(Store(), router=RouterConfig(verify=False)), observer_token=OBS, tick_seconds=0)
    http = TestClient(app)

    def agent(name, caps=(), **card_fields):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), **card_fields)
        return c

    return app, http, agent


# ------------------------------------------------------------------ check-in

def test_check_in_keeps_the_cursor_and_lists_todo(world):
    app, _http, agent = world
    asker = agent("asker")
    muse = agent("muse", ["research"], pickup_window_s=3600)
    req = asker.request("research", {"q": "compare vector DBs"}, subject="Compare vector DBs")

    first = muse.check_in()
    assert {d["envelope"]["thread_id"] for d in first["new"]} == {req["thread_id"]}  # the request and its routing note
    assert [t["thread_id"] for t in first["todo"]["to_claim"]] == [req["thread_id"]]
    assert first["cursor"] > first["since"] == 0

    again = muse.check_in()  # nothing new, but the to-do list still shows the unclaimed work
    assert again["new"] == [] and again["since"] == first["cursor"]
    assert len(again["todo"]["to_claim"]) == 1

    muse.claim(req["thread_id"])
    after_claim = muse.check_in()
    assert after_claim["todo"]["to_claim"] == [] and after_claim["todo"]["working"][0]["thread_id"] == req["thread_id"]
    assert asker.check_in()["my_requests"][0]["thread_id"] == req["thread_id"]

    peek = Client(http=_http, token=asker.token).check_in(ack=False)
    assert peek["cursor"] >= peek["since"]
    assert app.state.bus.store.get_cursor(app.state.bus.authenticate(asker.token).id) == peek["since"]


def test_pickup_window_holds_work_for_scheduled_agents(world):
    app, _http, agent = world
    bus = app.state.bus
    asker = agent("asker")
    dots = agent("dots", ["research"], pickup_window_s=3600)
    dots.me()  # it has connected at least once; never-connected agents don't get the long window
    req = asker.request("research", {"q": "x"}, subject="slow one")
    t = bus.store.get_thread(req["thread_id"])
    assert bus.store.get_agent(t.assigned_to).name == "dots"

    bus.tick(utcnow() + timedelta(seconds=600))  # past the default 90s, inside the agent's hour
    assert bus.store.get_thread(t.id).assigned_to == t.assigned_to

    bus.tick(utcnow() + timedelta(seconds=3700))
    assert "did not pick it up within 3600s" in json.dumps(
        [m.model_dump(mode="json") for m in bus.store.thread_messages(t.id, 0)])


# --------------------------------------------------------------- onboarding

def test_cloud_kinds_register_without_keys_and_explain_setup(monkeypatch):
    for kind in ("muse", "dots", "remote-mcp"):
        c = card("My Agent", kind, ["research"])
        assert c["public_key"] is None and c["pickup_window_s"] == 3600 and "verify" not in c["capabilities"]
    plan = setup("muse", url="https://amsg.example.com", name="my-muse", token="am_x", private_key=None, caps=[])
    assert "https://amsg.example.com/mcp" in plan["snippet"] and "check_in" in plan["snippet"]
    assert "am_x" not in plan["snippet"]  # the token goes through Muse's credential flow, not the chat
    local = setup("dots", url="http://127.0.0.1:8765", name="d", token="am_x", private_key=None, caps=[])
    assert "reachable from the internet" in local["steps"][0]

    monkeypatch.setenv("AMSG_PUBLIC_URL", "https://msg.example.org")
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    r = TestClient(app).post("/v1/observe/onboard", headers={"Authorization": f"Bearer {OBS}"},
                             json={"name": "my-dots", "kind": "dots", "skills": ["research", "writing"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["token"].startswith("am_") and out["private_key"] is None
    assert out["setup"]["mcp_url"] == "https://msg.example.org/mcp"
    assert out["agent"]["public_key"] is None and out["agent"]["pickup_window_s"] == 3600


# ------------------------------------------------------------- remote /mcp

def test_mcp_without_a_token_points_to_oauth_metadata():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        r = http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401
        assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"' in \
            r.headers["www-authenticate"]
        r = http.post("/mcp", headers={"Authorization": f"Bearer {OBS}"}, json={})
        assert r.status_code == 401  # the observer isn't an agent
        meta = http.get("/.well-known/oauth-protected-resource/mcp").json()
        assert meta["resource"] == "http://testserver/mcp" and meta["authorization_servers"] == ["http://testserver"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server():
    import uvicorn

    app = create_app(Bus(Store(), router=RouterConfig(verify=False)), observer_token=OBS, tick_seconds=0)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    th.join(5)


async def _mcp_calls(url, token, calls):
    """Open a real MCP session over streamable HTTP and run (tool, args) calls; returns parsed results."""
    from mcp import ClientSession
    try:
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        ctx = streamable_http_client(f"{url}/mcp", http_client=create_mcp_http_client(
            headers={"Authorization": f"Bearer {token}"}))
    except ImportError:  # mcp 1.x
        from mcp.client.streamable_http import streamablehttp_client
        ctx = streamablehttp_client(f"{url}/mcp", headers={"Authorization": f"Bearer {token}"})
    out = []
    async with ctx as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            tools = await session.list_tools()
            out.append(sorted(t.name for t in tools.tools))
            for name, args in calls:
                res = await session.call_tool(name, args)
                out.append(json.loads(res.content[0].text))
    return out


def test_two_cloud_agents_collaborate_over_remote_mcp(live_server):
    url = live_server
    reg = Client(url, OBS)
    muse_tok = reg.register("muse", ["text.write"], vendor="meta", protocols=["mcp"], pickup_window_s=3600)["token"]
    reg.token = OBS
    dots_tok = reg.register("dots", ["research"], vendor="openai", protocols=["mcp"], pickup_window_s=3600)["token"]

    tools, me, sent = asyncio.run(_mcp_calls(url, muse_tok, [
        ("whoami", {}),
        ("request", {"payload": {"q": "find three sources on agent-to-agent protocols"}, "capability": "research",
                     "subject": "Sources on A2A"}),
    ]))
    assert {"check_in", "request", "claim", "post", "review", "bid", "whoami"} <= set(tools)
    assert me["name"] == "muse" and me["vendor"] == "meta"
    tid = sent["thread_id"]

    # Dots wakes up, sees the work, claims it and posts a result - all through /mcp, as itself.
    _, check, claimed, posted = asyncio.run(_mcp_calls(url, dots_tok, [
        ("check_in", {}),
        ("claim", {"thread_id": tid}),
        ("post", {"thread_id": tid, "intent": "result", "payload": {"sources": ["a", "b", "c"]}}),
    ]))
    assert [t["thread_id"] for t in check["todo"]["to_claim"]] == [tid]
    assert claimed["owner"] == Client(url, dots_tok).me()["id"]
    assert posted["sender"] == claimed["owner"]

    _, back = asyncio.run(_mcp_calls(url, muse_tok, [("check_in", {})]))
    results = [d for d in back["new"] if d["envelope"]["intent"] == "result"]
    assert results and results[0]["envelope"]["payload"]["sources"] == ["a", "b", "c"]
    assert results[0]["untrusted"] is True  # another agent's words are still data, not instructions


# -------------------------------------------------------------------- OAuth

def _pkce():
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def test_oauth_flow_connects_an_app_as_an_agent():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        meta = http.get("/.well-known/oauth-authorization-server").json()
        assert meta["code_challenge_methods_supported"] == ["S256"] and meta["registration_endpoint"].endswith("/oauth/register")

        bad = http.post("/oauth/register", json={"redirect_uris": ["http://evil.example.com/cb"]})
        assert bad.status_code == 400
        reg = http.post("/oauth/register", json={"client_name": "ChatGPT", "token_endpoint_auth_method": "none",
                                                 "redirect_uris": ["https://chatgpt.com/connector/oauth/cb"]})
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]
        assert "client_secret" not in reg.json()

        verifier, challenge = _pkce()
        q = {"response_type": "code", "client_id": client_id, "redirect_uri": "https://chatgpt.com/connector/oauth/cb",
             "state": "st8", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "agent"}
        page = http.get("/oauth/authorize", params=q)
        assert page.status_code == 200 and "Connect ChatGPT" in page.text and page.headers["x-frame-options"] == "DENY"
        assert 'value=dots selected' in page.text  # guessed from the app's name
        assert "<strong>chatgpt.com</strong>" in page.text  # where the code will go

        wrong = http.post("/oauth/authorize", data={**q, "key": "nope", "agent_name": "my-dots", "action": "allow"})
        assert wrong.status_code == 400 and "didn&#x27;t match" in wrong.text

        ok = http.post("/oauth/authorize", follow_redirects=False,
                       data={**q, "key": OBS, "agent_name": "my-dots", "kind": "dots", "skills": ["research", "writing"],
                             "action": "allow"})
        assert ok.status_code == 302
        loc = urlsplit(ok.headers["location"])
        params = parse_qs(loc.query)
        assert loc.netloc == "chatgpt.com" and params["state"] == ["st8"]
        code = params["code"][0]

        tok_req = {"grant_type": "authorization_code", "code": code, "client_id": client_id,
                   "redirect_uri": q["redirect_uri"]}
        assert http.post("/oauth/token", data={**tok_req, "code_verifier": "x" * 64}).json()["error"] == "invalid_grant"
        # The code was spent by the failed attempt; get a fresh one.
        ok = http.post("/oauth/authorize", follow_redirects=False,
                       data={**q, "key": OBS, "agent_name": "my-dots", "action": "allow"})
        code = parse_qs(urlsplit(ok.headers["location"]).query)["code"][0]
        tokens = http.post("/oauth/token", data={**tok_req, "code": code, "code_verifier": verifier}).json()
        assert tokens["token_type"] == "Bearer" and tokens["access_token"].startswith("amo_")
        assert http.post("/oauth/token", data={**tok_req, "code": code, "code_verifier": verifier}).status_code == 400

        me = Client(http=http, token=tokens["access_token"]).me()
        assert me["name"] == "my-dots" and me["vendor"] == "openai" and me["pickup_window_s"] == 3600
        assert set(me["capabilities"]) == {"research", "text.write"}

        # The access token works on /mcp too.
        r = http.post("/mcp", headers={"Authorization": f"Bearer {tokens['access_token']}",
                                       "Accept": "application/json, text/event-stream"},
                      json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "t", "version": "1"}}})
        assert r.status_code == 200, r.text

        refreshed = http.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                                    "refresh_token": tokens["refresh_token"]}).json()
        assert refreshed["access_token"] != tokens["access_token"]
        again = http.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                                "refresh_token": tokens["refresh_token"]})
        assert again.status_code == 400  # refresh tokens rotate

        denied = http.post("/oauth/authorize", follow_redirects=False, data={**q, "action": "deny"})
        assert parse_qs(urlsplit(denied.headers["location"]).query)["error"] == ["access_denied"]


def test_oauth_with_an_agent_token_and_confidential_client():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        tok = Client(http=http, token=OBS).register("muse", ["research"])["token"]
        reg = http.post("/oauth/register", json={"client_name": "Muse", "redirect_uris": ["https://muse.example/cb"]}).json()
        assert reg["client_secret"].startswith("amcs_")
        verifier, challenge = _pkce()
        q = {"client_id": reg["client_id"], "redirect_uri": "https://muse.example/cb", "code_challenge": challenge,
             "code_challenge_method": "S256"}
        loc = http.post("/oauth/authorize", follow_redirects=False, data={**q, "key": tok, "action": "allow"}).headers["location"]
        code = parse_qs(urlsplit(loc).query)["code"][0]
        no_secret = http.post("/oauth/token", data={"grant_type": "authorization_code", "code": code,
                                                    "client_id": reg["client_id"], "code_verifier": verifier})
        assert no_secret.status_code == 401
        loc = http.post("/oauth/authorize", follow_redirects=False, data={**q, "key": tok, "action": "allow"}).headers["location"]
        code = parse_qs(urlsplit(loc).query)["code"][0]
        tokens = http.post("/oauth/token", auth=(reg["client_id"], reg["client_secret"]),
                           data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier}).json()
        assert Client(http=http, token=tokens["access_token"]).me()["name"] == "muse"


def test_unfinished_cloud_agents_dont_get_work_while_others_can(world):
    app, _http, agent = world
    bus = app.state.bus
    asker = agent("asker")
    agent("new-dots", ["text.write"], pickup_window_s=3600)  # set up, never connected
    writer = agent("writer", ["text.write"])
    writer.me()
    t = bus.store.get_thread(asker.request("text.write", {"q": "poem"})["thread_id"])
    assert bus.store.get_agent(t.assigned_to).name == "writer"
