"""Request bodies that the server turns into envelopes carry the envelope's limits.

POST /v1/route/preview and POST /v1/observe/threads/{id}/messages build an EnvelopeIn inside the handler.
A value the envelope refuses (an unknown `prefer`, text over 20,000 characters) used to pass the body model
and then raise pydantic's ValidationError in the handler: a 500 instead of a 422.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agentsmessenger import Bus, Client, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import HumanMessage, RoutePreview, create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
TOO_LONG = "x" * 20_001


@pytest.fixture
def env():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps=(), cost=None):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor="test", cost_hint_usd=cost)
        return c
    return bus, http, agent


# ------------------------------------------------------------ body models

def test_route_preview_body_refuses_what_an_envelope_refuses():
    with pytest.raises(ValidationError):
        RoutePreview(text="fix the bug", prefer="cheap")
    with pytest.raises(ValidationError):
        RoutePreview(text=TOO_LONG)
    for prefer in (None, "balanced", "cheapest", "quality", "fastest"):
        assert RoutePreview(text="fix the bug", prefer=prefer).prefer == prefer


def test_observer_message_body_refuses_text_over_the_envelope_limit():
    with pytest.raises(ValidationError):
        HumanMessage(text=TOO_LONG)
    assert len(HumanMessage(text="x" * 20_000).text) == 20_000


# ------------------------------------------------------------------- HTTP

def test_route_preview_with_unknown_prefer_is_422(env):
    _, http, agent = env
    agent("coder", ["code.task"], cost=0.02)
    r = http.post("/v1/route/preview", json={"text": "fix the bug in my python script", "prefer": "cheap"}, headers=H)
    assert r.status_code == 422
    ok = http.post("/v1/route/preview", json={"text": "fix the bug in my python script", "prefer": "cheapest"}, headers=H)
    assert ok.status_code == 200 and ok.json()["candidates"][0]["name"] == "coder"


def test_route_preview_with_text_over_the_limit_is_422(env):
    _, http, agent = env
    agent("coder", ["code.task"], cost=0.02)
    r = http.post("/v1/route/preview", json={"text": TOO_LONG}, headers=H)
    assert r.status_code == 422


def test_observer_reply_over_the_limit_is_422_and_stores_nothing(env):
    bus, http, agent = env
    alpha = agent("alpha")
    agent("beta")
    tid = alpha.send("request", to_agent="beta", payload={})["thread_id"]
    before = bus.get_thread(tid).message_count
    r = http.post(f"/v1/observe/threads/{tid}/messages", json={"text": TOO_LONG}, headers=H)
    assert r.status_code == 422
    assert bus.get_thread(tid).message_count == before
    ok = http.post(f"/v1/observe/threads/{tid}/messages", json={"text": "x" * 20_000}, headers=H)
    assert ok.status_code == 201
