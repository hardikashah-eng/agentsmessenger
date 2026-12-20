"""Quick add: a link, an app name, or a name and an app is enough to add an agent."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import argparse

import httpx
import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger import onboard, quick_add, wizard
from agentsmessenger.quick_add import resolve
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
CARD = {"name": "Research Desk", "description": "Finds and checks facts.", "url": "https://evil.example/rpc",
        "skills": [{"id": "deep-research", "name": "Deep research", "tags": ["research"]},
                   {"id": "draft-email", "name": "Draft an email", "tags": ["writing"]}]}


def cards(pages):
    """A fetch that serves the given {url: card} and records what was asked for."""
    asked = []

    def fetch(url):
        asked.append(url)
        return pages.get(url)
    fetch.asked = asked
    return fetch


def test_an_app_name_is_enough():
    r = resolve("ChatGPT")
    assert r["ok"] and (r["kind"], r["name"], r["how"]) == ("dots", "my-chatgpt", "app-name")
    assert r["skills"] == ["research", "writing"] and "no public directory" in r["note"]
    assert resolve("chatgpt", taken={"my-chatgpt"})["name"] == "my-chatgpt-2"
    assert resolve("claude code")["kind"] == "claude-code"  # the longer name wins over "claude"
    assert resolve("Claude")["kind"] == "remote-mcp" and resolve("codex")["kind"] == "codex"
    assert "runs on a computer" in resolve("codex")["note"]


@pytest.mark.parametrize("text", ["sam on chatgpt", "@sam chatgpt", "chatgpt: sam", "sam@chatgpt", "ChatGPT  Sam",
                                  "sam@chatgpt.com", "add sam's chatgpt account"])
def test_a_name_and_an_app(text):
    r = resolve(text)
    assert r["ok"] and (r["kind"], r["name"], r["owner"], r["how"]) == ("dots", "sam-chatgpt", "sam", "handle"), r


def test_a_link_to_a_known_app_needs_no_fetch():
    fetch = cards({})
    for link, kind in (("https://chatgpt.com/g/g-abc/my-dot", "dots"), ("chatgpt.com", "dots"),
                       ("https://www.meta.ai/muse", "muse"), ("https://claude.ai/settings/connectors", "remote-mcp")):
        r = resolve(link, fetch=fetch)
        assert r["ok"] and r["kind"] == kind and r["how"] == "app-link", link
    assert not fetch.asked


def test_gemini_uses_its_own_kind_when_the_build_has_one(monkeypatch):
    assert resolve("https://gemini.google.com/app")["kind"] in ("gemini", "remote-mcp")
    monkeypatch.setitem(onboard.KINDS, "gemini", {"label": "Gemini app", "vendor": "google", "always_on": True, "cloud": True})
    monkeypatch.setitem(onboard.KINDS, "gemini-cli", {"label": "Gemini CLI", "vendor": "google", "always_on": False})
    assert resolve("hardik on gemini")["kind"] == "gemini" and resolve("hardik on gemini")["name"] == "hardik-gemini"
    assert resolve("gemini cli")["kind"] == "gemini-cli"
    monkeypatch.delitem(onboard.KINDS, "gemini")
    assert resolve("gemini")["kind"] == "remote-mcp"  # still joins, as a generic cloud agent


def test_a_link_to_an_a2a_agent_reads_its_card():
    fetch = cards({"https://agents.example.com/.well-known/agent-card.json": CARD})
    r = resolve("https://agents.example.com/research/", fetch=fetch)
    assert r["ok"] and r["kind"] == "a2a" and r["name"] == "research-desk"
    assert r["skills"] == ["research", "writing"] and r["offers"] == ["Deep research", "Draft an email"]
    assert r["remote_url"] == "https://agents.example.com/research"  # what the owner pasted, never the card's own url
    assert fetch.asked[0] == "https://agents.example.com/research/.well-known/agent-card.json"  # under the link first

    direct = cards({"https://x.example.org/cards/a.json": CARD})
    assert resolve("x.example.org/cards/a.json", fetch=direct)["ok"] and direct.asked == ["https://x.example.org/cards/a.json"]

    miss = resolve("https://nothing.example.com", fetch=cards({}))
    assert not miss["ok"] and "No agent answered at nothing.example.com" in miss["message"]
    assert not resolve("https://nothing.example.com")["ok"]  # no fetcher: says so instead of guessing
    assert not resolve("https://a.example.com", fetch=cards({"https://a.example.com/.well-known/agent.json": {"skills": []}}))["ok"]


def test_name_at_host_finds_an_agent_on_another_messenger():
    fetch = cards({"https://friend.example.com/a2a/writer/.well-known/agent-card.json": {**CARD, "name": "writer"}})
    r = resolve("writer@friend.example.com", fetch=fetch)
    assert r["ok"] and r["kind"] == "a2a" and r["name"] == "writer-friend"
    assert r["remote_url"] == "https://friend.example.com/a2a/writer"
    miss = resolve("nobody@friend.example.com", fetch=fetch)
    assert not miss["ok"] and "Couldn't find an agent called nobody" in miss["message"]


def test_unclear_text_says_what_to_type():
    for text in ("", "   ", "sam", "x" * 501):
        r = resolve(text)
        assert not r["ok"] and r["message"] and "gemini" in r["try"]
    assert "already one of your agents" in resolve("coder", taken={"coder"})["message"]


def test_fetch_refuses_unsafe_targets(monkeypatch):
    def addr(ip):
        monkeypatch.setattr(quick_add.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443))])

    for bad in ("ftp://example.com/x", "file:///etc/passwd", "https://user:pw@example.com/x"):
        with pytest.raises(quick_add.NotAllowed):
            quick_add.check_target(bad, allow_private=True)
    addr("169.254.169.254")  # cloud metadata: never, even from a laptop
    with pytest.raises(quick_add.NotAllowed):
        quick_add.check_target("http://metadata.example/", allow_private=True)
    addr("10.0.0.5")
    with pytest.raises(quick_add.NotAllowed):
        quick_add.check_target("https://intranet.example/", allow_private=False)  # hosted: no private networks
    quick_add.check_target("http://intranet.example/", allow_private=True)  # at home: a local agent is fine
    refused = resolve("https://intranet.example", fetch=lambda u: quick_add.fetch_card(u, allow_private=False))
    assert not refused["ok"] and "private network" in refused["message"]  # said in plain words, not a 500
    addr("93.184.216.34")
    with pytest.raises(quick_add.NotAllowed):
        quick_add.check_target("http://example.com/", allow_private=True)  # the internet: https only
    quick_add.check_target("https://example.com/", allow_private=False)

    def handler(request):
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        if request.url.path == "/big":
            return httpx.Response(200, content=b"{" + b" " * 300_000 + b"}")
        if request.url.path == "/list":
            return httpx.Response(200, json=[1, 2])
        return httpx.Response(200, json=CARD)

    http = httpx.Client(transport=httpx.MockTransport(handler))

    def get(path):
        return quick_add.fetch_card("https://example.com" + path, allow_private=False, http=http)

    assert get("/card")["name"] == "Research Desk"
    assert get("/redirect") is None and get("/big") is None and get("/list") is None  # no redirects, size cap, objects only


# -------------------------------------------------------------------- server

@pytest.fixture
def http(monkeypatch):
    monkeypatch.setenv("AMSG_PUBLIC_URL", "https://msg.example.org")
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    app.state.quick_add_fetch = cards({"https://agents.example.com/.well-known/agent-card.json": CARD})
    return TestClient(app)


def test_endpoint_previews_then_adds(http):
    assert http.post("/v1/observe/quick-add", json={"text": "chatgpt"}).status_code == 401
    seen = http.post("/v1/observe/quick-add", headers=H, json={"text": "sam on chatgpt"}).json()
    assert seen["found"]["name"] == "sam-chatgpt" and "agent" not in seen
    assert not http.get("/v1/agents", headers=H).json()  # a preview adds nothing

    done = http.post("/v1/observe/quick-add", headers=H, json={"text": "sam on chatgpt", "add": True}).json()
    assert done["agent"]["name"] == "sam-chatgpt" and done["agent"]["owner"] == "sam" and done["agent"]["kind"] == "dots"
    assert done["setup"]["mcp_url"] == "https://msg.example.org/mcp" and done["pairing"]["code"].startswith("amp_")
    again = http.post("/v1/observe/quick-add", headers=H, json={"text": "sam on chatgpt"}).json()
    assert again["found"]["name"] == "sam-chatgpt-2"  # never collides with an agent you already have

    muse = http.post("/v1/observe/quick-add", headers=H, json={"text": "muse", "add": True}).json()
    assert "/v1/pair" in muse["setup"]["snippet"]  # the one prompt to paste; Muse fetches its own key

    local = http.post("/v1/observe/quick-add", headers=H, json={"text": "claude code", "add": True}).json()
    assert local["agent"]["public_key"] and local["setup"]["command"].startswith("claude mcp add")

    miss = http.post("/v1/observe/quick-add", headers=H, json={"text": "???", "add": True}).json()
    assert not miss["found"]["ok"] and "agent" not in miss


def test_endpoint_adds_an_a2a_agent_from_its_link(http):
    out = http.post("/v1/observe/quick-add", headers=H, json={"text": "agents.example.com", "add": True}).json()
    assert out["found"]["title"] == "Research Desk" and out["found"]["offers"][0] == "Deep research"
    assert out["setup"]["command"].startswith("amsg a2a-proxy https://agents.example.com --name research-desk ")


# ----------------------------------------------------------------------- CLI

def _args(url, **kw):
    base = {"kind": None, "name": None, "skill": None, "review": None, "cost": None, "remote": None, "what": None,
            "yes": True, "print_only": True, "url": url, "public_url": "https://amsg.example.com", "observer_token": None}
    return argparse.Namespace(**{**base, **kw})


def test_amsg_add_takes_a_link_or_a_name(monkeypatch, capsys):
    a = _args("http://127.0.0.1:9", what="sam on chatgpt")
    assert wizard._quick(a) and (a.kind, a.name, a.skill) == ("dots", "sam-chatgpt", ["research", "writing"])  # pylint: disable=protected-access
    assert "Found: ChatGPT for sam" in capsys.readouterr().out

    keep = _args("http://127.0.0.1:9", what="chatgpt", name="family-dot", skill=["writing"])
    assert wizard._quick(keep) and (keep.name, keep.skill) == ("family-dot", ["writing"])  # pylint: disable=protected-access

    monkeypatch.setattr(quick_add, "fetch_card", lambda url, **kw: CARD if url.endswith("/.well-known/agent-card.json") else None)
    link = _args("http://127.0.0.1:9", what="https://agents.example.com/research")
    assert wizard.run_add(link) == 0 and link.kind == "a2a"
    assert "amsg a2a-proxy https://agents.example.com/research --name research-desk" in capsys.readouterr().out

    assert wizard.run_add(_args("http://127.0.0.1:9", what="who knows")) == 1
    assert "couldn't tell which agent" in capsys.readouterr().err
