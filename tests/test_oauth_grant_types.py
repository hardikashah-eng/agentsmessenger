"""OAuth grant types: only apps that registered refresh_token get refresh tokens or may use that grant."""

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.home import Home
from agentsmessenger.models import AgentCard
from agentsmessenger.oauth import GRANT_TYPES, _client_allows, _mint_tokens, _registered_grants
from agentsmessenger.onboard import card
from agentsmessenger.server import create_app

OBS = "obs_test"
CB = "https://app.example/cb"


# ------------------------------------------------------------- function level

def test_registration_defaults_to_both_grants():
    assert _registered_grants(None) == (list(GRANT_TYPES), None)
    assert _registered_grants([]) == (list(GRANT_TYPES), None)


def test_registration_keeps_only_supported_grants():
    assert _registered_grants(["authorization_code"]) == (["authorization_code"], None)
    kept, problem = _registered_grants(["client_credentials", "authorization_code", "implicit"])
    assert kept == ["authorization_code"] and problem is None
    assert _registered_grants(["refresh_token", "authorization_code"])[0] == ["authorization_code", "refresh_token"]


def test_registration_refuses_malformed_or_missing_authorization_code():
    assert _registered_grants("authorization_code refresh_token")[1] == "grant_types must be a list of strings"
    assert _registered_grants([1, "authorization_code"])[1] == "grant_types must be a list of strings"
    assert _registered_grants(["refresh_token"])[1] == "authorization_code grant is required"


def test_client_allows_follows_the_registration():
    assert _client_allows({"grant_types": ["authorization_code", "refresh_token"]}, "refresh_token")
    assert not _client_allows({"grant_types": ["authorization_code"]}, "refresh_token")
    assert not _client_allows({"grant_types": ["authorization_code", "client_credentials"]}, "client_credentials")
    assert _client_allows({"grant_types": "authorization_code refresh_token"}, "refresh_token")


def test_clients_stored_without_grant_types_keep_both_grants():
    assert _client_allows({}, "refresh_token") and _client_allows({}, "authorization_code")
    assert _client_allows({"grant_types": None}, "refresh_token")


def _stored_client(store, grants):
    client_id = store.oauth_add_client({"client_name": "t", "redirect_uris": [CB], "grant_types": grants}, None)
    return store.oauth_client(client_id)


def test_no_refresh_token_for_a_client_without_the_grant():
    store = Store()
    client = _stored_client(store, ["authorization_code"])
    body = _mint_tokens(store, client, "agent-1", "agent")
    assert body["access_token"].startswith("amo_") and "refresh_token" not in body
    assert store.oauth_status("agent-1")["ever"]


def test_refresh_token_for_a_client_with_the_grant():
    store = Store()
    client = _stored_client(store, ["authorization_code", "refresh_token"])
    body = _mint_tokens(store, client, "agent-1", "agent")
    assert body["refresh_token"].startswith("amr_")
    assert store.oauth_take_refresh(body["refresh_token"], client["client_id"]) == {"agent_id": "agent-1", "scope": "agent"}


def test_home_does_not_call_a_fresh_access_only_sign_in_expired():
    bus = Bus(Store())
    agent, _ = bus.register(AgentCard(**card("my-dots", "dots", ["general"])))
    client = _stored_client(bus.store, ["authorization_code"])
    _mint_tokens(bus.store, client, agent.id, "agent")
    texts = [i["text"] for i in Home(bus).check(bus.store.get_agent("my-dots"))["items"]]
    assert "ChatGPT's sign-in has expired." not in texts


# ------------------------------------------------------------------ over HTTP

def _code(http, client_id):
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"client_id": client_id, "redirect_uri": CB, "code_challenge": challenge, "code_challenge_method": "S256",
         "key": OBS, "agent_name": "grant-test", "action": "allow"}
    loc = http.post("/oauth/authorize", follow_redirects=False, data=q).headers["location"]
    return parse_qs(urlsplit(loc).query)["code"][0], verifier


def test_refresh_grant_is_refused_for_apps_that_did_not_register_it():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        reg = http.post("/oauth/register", json={"client_name": "Code only", "token_endpoint_auth_method": "none",
                                                 "redirect_uris": [CB],
                                                 "grant_types": ["authorization_code", "client_credentials"]})
        assert reg.status_code == 201 and reg.json()["grant_types"] == ["authorization_code"]
        client_id = reg.json()["client_id"]
        code, verifier = _code(http, client_id)
        tokens = http.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": client_id,
                                                 "code": code, "code_verifier": verifier}).json()
        assert tokens["access_token"].startswith("amo_") and "refresh_token" not in tokens
        refused = http.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                                  "refresh_token": "amr_whatever"})
        assert refused.status_code == 400 and refused.json()["error"] == "unauthorized_client"
        bad = http.post("/oauth/register", json={"redirect_uris": [CB], "grant_types": "authorization_code"})
        assert bad.status_code == 400 and bad.json()["error"] == "invalid_client_metadata"


def test_apps_that_omit_grant_types_still_get_rotating_refresh_tokens():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        reg = http.post("/oauth/register", json={"client_name": "Default", "token_endpoint_auth_method": "none",
                                                 "redirect_uris": [CB]}).json()
        assert reg["grant_types"] == list(GRANT_TYPES)
        code, verifier = _code(http, reg["client_id"])
        tokens = http.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": reg["client_id"],
                                                 "code": code, "code_verifier": verifier}).json()
        refreshed = http.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": reg["client_id"],
                                                    "refresh_token": tokens["refresh_token"]})
        assert refreshed.status_code == 200 and refreshed.json()["refresh_token"] != tokens["refresh_token"]
        unknown = http.post("/oauth/token", data={"grant_type": "password", "client_id": reg["client_id"]})
        assert unknown.json()["error"] == "unsupported_grant_type"
