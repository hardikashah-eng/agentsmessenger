"""The consent page guesses an OAuth client's agent kind from whole words of its name, not substrings."""

import base64
import hashlib

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard
from agentsmessenger.onboard import card
from agentsmessenger.oauth import _guess_kind
from agentsmessenger.server import create_app

OBS = "obs_test"


@pytest.mark.parametrize("name", ["Metabase", "Anecdote", "Dotnet tool", "Museum guide", "Amused bot", "Dotty",
                                  "Metadata sync", "Polydot"])
def test_a_brand_inside_another_word_is_not_that_brand(name):
    assert _guess_kind(name) == "remote-mcp"


@pytest.mark.parametrize(("name", "kind"), [
    ("ChatGPT", "dots"), ("OpenAI connector", "dots"), ("Dots", "dots"), ("ChatGPT Dot", "dots"), ("my-dots", "dots"),
    ("Muse", "muse"), ("Meta AI", "muse"), ("Meta Muse", "muse"), ("muse_agent", "muse"),
    ("Gemini", "gemini"), ("Google Gemini app", "gemini"), ("Claude", "remote-mcp"), ("", "remote-mcp"),
])
def test_whole_word_brands_still_match(name, kind):
    assert _guess_kind(name) == kind


def _authorize_page(http, client_name):
    reg = http.post("/oauth/register", json={"client_name": client_name, "token_endpoint_auth_method": "none",
                                             "redirect_uris": ["https://app.example.com/cb"]}).json()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 64).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": "https://app.example.com/cb",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    page = http.get("/oauth/authorize", params=q)
    assert page.status_code == 200
    return page.text


def test_an_unrelated_app_is_not_offered_the_waiting_chatgpt_agent():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    app.state.bus.register(AgentCard(**card("family-dot", "dots", ["writing"])))
    with TestClient(app) as http:
        page = _authorize_page(http, "Metabase")
        assert 'value="family-dot"' not in page  # the ChatGPT agent stays for ChatGPT
        assert "value=remote-mcp selected" in page and 'value="my-remote-mcp"' in page

        page = _authorize_page(http, "ChatGPT")
        assert 'value="family-dot"' in page and "value=dots selected" in page
