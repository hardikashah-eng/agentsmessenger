"""Credentials with non-ASCII characters are wrong credentials (401), not a server error.

hmac.compare_digest raises TypeError when either str argument has a non-ASCII character. Raw
header bytes are decoded as Latin-1, and ?token= and cookies can carry any character, so the
observer-token, session-cookie and setup-code checks must compare bytes.
"""

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.owner import CLAIM_WINDOW_S, COOKIE, Owner, same_secret
from agentsmessenger.server import create_app

OBS = "obs_test"


def test_same_secret_answers_instead_of_raising():
    assert same_secret("obs_abc", "obs_abc")
    assert not same_secret("obs_abd", "obs_abc")
    assert not same_secret("\u00e9", "obs_abc")
    assert not same_secret("obs_abc", "\u00e9")
    assert same_secret("caf\u00e9", "caf\u00e9")
    assert not same_secret(None, "obs_abc")
    assert not same_secret("", "")


def test_session_cookie_with_non_ascii_signature_is_not_valid():
    owner = Owner(Store(), observer_token=OBS)
    assert owner.valid_session(owner.new_session())
    assert not owner.valid_session("99999999999.\u00e9")
    assert not owner.valid_session("99999999999.sig\u2603")


def test_setup_code_with_non_ascii_characters_is_refused(monkeypatch):
    owner = Owner(Store(), observer_token=OBS)
    owner.started -= CLAIM_WINDOW_S + 1  # past the open setup window: only a correct code works
    monkeypatch.delenv("AMSG_SETUP_CODE", raising=False)
    assert not owner.can_set_up("\u00e9")
    assert owner.can_set_up(OBS)
    monkeypatch.setenv("AMSG_SETUP_CODE", "c\u00f3digo")
    assert not owner.can_set_up("codigo")
    assert owner.can_set_up("c\u00f3digo")


def test_http_endpoints_answer_401_to_non_ascii_credentials():
    http = TestClient(create_app(Bus(Store()), observer_token=OBS, tick_seconds=0))
    bad = {"Authorization": b"Bearer obs_t\xe9st"}
    assert http.get("/v1/observe/threads", headers=bad).status_code == 401
    assert http.get("/v1/me", headers=bad).status_code == 401
    assert http.get("/v1/agents", headers=bad).status_code == 401
    assert http.get("/v1/observe/stream", params={"token": "obs_t\u00e9st"}).status_code == 401
    cookie = {"Cookie": f"{COOKIE}=99999999999.sig\u00e9".encode()}
    assert http.get("/v1/observe/threads", headers=cookie).status_code == 401
    # The real observer token still works.
    assert http.get("/v1/observe/threads", headers={"Authorization": f"Bearer {OBS}"}).status_code == 200
