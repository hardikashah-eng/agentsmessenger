"""OAuth revocation: an app may revoke only the tokens issued to it (RFC 7009 section 2.1)."""

import secrets
from datetime import timedelta

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, utcnow
from agentsmessenger.server import create_app

OBS = "obs_test"
CB = "https://app.example/cb"


def _setup():
    """A store with one agent, two registered public apps, and an access and a refresh token issued to the first."""
    store = Store()
    agent, _ = store.register_agent(AgentCard(name="muse"))
    first = store.oauth_add_client({"client_name": "first", "redirect_uris": [CB]}, None)
    second = store.oauth_add_client({"client_name": "second", "redirect_uris": [CB]}, None)
    access, refresh = "amo_" + secrets.token_urlsafe(32), "amr_" + secrets.token_urlsafe(32)
    now = utcnow()
    store.oauth_save_token(access, "access", first, agent.id, "agent", now + timedelta(hours=1))
    store.oauth_save_token(refresh, "refresh", first, agent.id, "agent", now + timedelta(days=1))
    return store, first, second, access, refresh


# ------------------------------------------------------------------ store level

def test_another_app_cannot_revoke_an_access_token():
    store, first, second, access, _ = _setup()
    assert store.oauth_revoke(access, second) is False
    agent = store.agent_by_token(access)
    assert agent is not None and agent.name == "muse"
    assert store.oauth_revoke(access, first) is True
    assert store.agent_by_token(access) is None


def test_another_app_cannot_revoke_a_refresh_token():
    store, first, second, _, refresh = _setup()
    assert store.oauth_revoke(refresh, second) is False
    data = store.oauth_take_refresh(refresh, first)
    assert data is not None and data["scope"] == "agent"


def test_the_owning_app_revokes_its_refresh_token():
    store, first, _, _, refresh = _setup()
    assert store.oauth_revoke(refresh, first) is True
    assert store.oauth_take_refresh(refresh, first) is None


def test_an_unknown_token_counts_as_revoked():
    store, first, second, _, _ = _setup()
    assert store.oauth_revoke("amo_" + secrets.token_urlsafe(32), first) is True
    assert store.oauth_revoke("", second) is True


# --------------------------------------------------------------- endpoint level

def test_revoke_endpoint_refuses_another_apps_token():
    store, first, second, access, _ = _setup()
    app = create_app(Bus(store), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        refused = http.post("/oauth/revoke", data={"client_id": second, "token": access})
        assert refused.status_code == 400 and refused.json()["error"] == "unauthorized_client"
        assert store.agent_by_token(access) is not None
        unknown = http.post("/oauth/revoke", data={"client_id": second, "token": "amo_" + secrets.token_urlsafe(32)})
        assert unknown.status_code == 200
        assert http.post("/oauth/revoke", data={"client_id": first, "token": access}).status_code == 200
        assert store.agent_by_token(access) is None
