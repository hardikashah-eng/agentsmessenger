"""Gemini joins three ways: the Gemini CLI on your computer, an always-on Gemini API bot, and the Gemini app
as a cloud agent that signs in with OAuth."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger import onboard, wizard
from agentsmessenger.cli import main as cli_main
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
KW = {"url": "http://127.0.0.1:8765", "name": "me", "token": "am_tok", "private_key": "pk", "caps": ["code.task"]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("agentsmessenger.agent.CREDENTIALS", tmp_path / ".amsg" / "agents.json")
    return tmp_path


def test_gemini_cards():
    cli = onboard.card("My Gemini", "gemini-cli", ["coding"])
    assert cli["vendor"] == "google" and cli["capabilities"] == ["code.task"] and cli["protocols"] == ["mcp"]
    bot = onboard.card("g-bot", "gemini-bot", ["writing"], public_key="pub")
    assert bot["capabilities"] == ["text.write", "verify"] and bot["public_key"] == "pub"  # bots sign and review
    app = onboard.card("g-app", "gemini", ["research"], public_key="pub")
    assert app["public_key"] is None and app["pickup_window_s"] == 3600 and "verify" not in app["capabilities"]


def test_gemini_cli_setup_runs_one_command_or_merges_settings(home):
    plan = onboard.setup("gemini-cli", **KW)
    assert plan["argv"][:5] == ["gemini", "mcp", "add", "-s", "user"]
    assert plan["argv"][-3:] == ["agents-messenger-me", "amsg", "mcp"]  # options first, then name and command
    assert {"AMSG_URL=http://127.0.0.1:8765", "AMSG_TOKEN=am_tok", "AMSG_SIGNING_KEY=pk"} <= set(plan["argv"])

    settings = home / ".gemini" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"httpUrl": "https://x.example/mcp"}}}))
    assert plan["merge_json"]["path"] == str(settings)
    onboard.apply(plan)
    data = json.loads(settings.read_text())
    assert data["theme"] == "dark" and set(data["mcpServers"]) == {"other", "agents-messenger-me"}
    assert data["mcpServers"]["agents-messenger-me"] == {
        "command": "amsg", "args": ["mcp"],
        "env": {"AMSG_URL": "http://127.0.0.1:8765", "AMSG_TOKEN": "am_tok", "AMSG_SIGNING_KEY": "pk"}}


def test_gemini_bot_script_uses_the_genai_sdk(home):
    plan = onboard.setup("gemini-bot", **KW, agent_card={"vendor": "google", "description": "helper"})
    script = plan["write_file"]["content"]
    compile(script, "bot.py", "exec")
    assert "from google import genai" in script and "generate_content(model=MODEL" in script
    assert 'os.environ["AMSG_MODEL"]' in script  # no model name baked in
    assert plan["command"].startswith("pip install google-genai && GEMINI_API_KEY=... AMSG_MODEL=... python ")
    assert plan["write_file"]["path"] == str(home / ".amsg" / "bots" / "me.py")
    assert any("AMSG_MODEL" in s for s in plan["steps"])
    assert "AMSG_MODEL" not in onboard.setup("claude-bot", **KW)["command"]  # Claude bots keep their default


def test_gemini_app_connects_with_oauth_steps(monkeypatch):
    plan = onboard.cloud_setup("gemini", url="https://amsg.example.com", name="my-gemini")
    assert plan["mcp_url"] == "https://amsg.example.com/mcp" and "check_in" in plan["snippet"]
    assert "Connected Apps" in plan["steps"][0] and "Add a custom app" in plan["steps"][1]
    assert "reachable from the internet" in onboard.cloud_setup("gemini", url="http://localhost:8765", name="g")["steps"][0]

    monkeypatch.setenv("AMSG_PUBLIC_URL", "https://msg.example.org")
    http = TestClient(create_app(Bus(Store()), observer_token=OBS, tick_seconds=0))
    assert {"gemini", "gemini-cli", "gemini-bot"} <= set(http.get("/v1/onboard/options").json()["kinds"])
    r = http.post("/v1/observe/onboard", headers=H, json={"name": "My Gemini", "kind": "gemini", "skills": ["research"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["agent"]["vendor"] == "google" and body["private_key"] is None
    assert body["setup"]["mcp_url"] == "https://msg.example.org/mcp"

    check = http.get("/v1/observe/agents/my-gemini/check", headers=H).json()
    assert check["status"] == "problem" and check["items"][0]["text"] == "Gemini hasn't signed in yet."
    assert "custom app" in check["items"][0]["fix"]


def test_oauth_consent_guesses_gemini_and_prefills_the_waiting_agent():
    http = TestClient(create_app(Bus(Store()), observer_token=OBS, tick_seconds=0))
    http.post("/v1/observe/onboard", headers=H, json={"name": "my-gemini", "kind": "gemini", "skills": ["research"]})
    reg = http.post("/oauth/register", json={"client_name": "Gemini", "token_endpoint_auth_method": "none",
                                             "redirect_uris": ["https://gemini.google.com/oauth/callback"]})
    assert reg.status_code == 201
    q = {"response_type": "code", "client_id": reg.json()["client_id"], "state": "s", "code_challenge": "c" * 43,
         "redirect_uri": "https://gemini.google.com/oauth/callback", "code_challenge_method": "S256"}
    page = http.get("/oauth/authorize", params=q)
    assert page.status_code == 200 and "my-gemini" in page.text and "value=gemini selected" in page.text


def test_amsg_add_accepts_the_gemini_kinds(monkeypatch):
    seen = {}
    monkeypatch.setattr(wizard, "run_add", lambda a: seen.setdefault("kind", a.kind) and 0)
    for kind in ("gemini-cli", "gemini-bot", "gemini"):
        seen.clear()
        assert cli_main(["add", "--kind", kind, "--yes"]) == 0 and seen["kind"] == kind
    assert set(wizard.DEFAULT_SKILLS) >= set(onboard.KINDS) - {"a2a"}  # every kind has default skills
