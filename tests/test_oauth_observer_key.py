"""The OAuth consent page takes the observer token as well as the password, whatever the token looks like.

An operator may choose the observer token (AMSG_OBSERVER_TOKEN, "a long random value" in the deploy docs), so it
needn't start with obs_. Such a token must not be tried as a password: each use counted as a wrong password, and
after ten in 15 minutes the owner could no longer sign in, nor connect an app with that same valid token.
"""

import base64
import hashlib

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.oauth import read_owner_key
from agentsmessenger.owner import Owner
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

PW = "correct horse battery"
TOKEN = "my-own-observer-token-for-tests"  # chosen by the operator: no obs_ prefix


def _is_observer(token: str | None) -> bool:
    return token == TOKEN


def _owner_with_password() -> Owner:
    owner = Owner(Store(), TOKEN)
    owner.set_password(PW)
    return owner


def test_observer_token_is_not_counted_as_a_wrong_password():
    owner = _owner_with_password()
    verdicts = [read_owner_key(owner, TOKEN, "203.0.113.7", _is_observer) for _ in range(12)]
    assert verdicts == ["owner"] * 12
    assert not owner.throttled("203.0.113.7")
    assert read_owner_key(owner, PW, "203.0.113.7", _is_observer) == "owner"


def test_wrong_passwords_are_still_counted_and_throttled():
    owner = _owner_with_password()
    verdicts = [read_owner_key(owner, "not the password", "203.0.113.8", _is_observer) for _ in range(11)]
    assert verdicts == ["other"] * 10 + ["throttled"]
    assert read_owner_key(owner, PW, "203.0.113.8", _is_observer) == "throttled"
    assert read_owner_key(owner, TOKEN, "203.0.113.8", _is_observer) == "owner"  # a 32-character secret, not a guess


def test_agent_tokens_and_empty_keys_are_not_password_guesses():
    owner = _owner_with_password()
    for key in ["am_" + "x" * 30, "obs_wrong", ""] * 5:
        assert read_owner_key(owner, key, "203.0.113.9", _is_observer) == "other"
    assert not owner.throttled("203.0.113.9")
    assert read_owner_key(None, TOKEN, "203.0.113.9", _is_observer) == "owner"
    assert read_owner_key(None, PW, "203.0.113.9", _is_observer) == "other"


def test_consenting_with_a_chosen_observer_token_keeps_the_owner_able_to_sign_in():
    app = create_app(Bus(Store(), router=RouterConfig(verify=False)), observer_token=TOKEN, tick_seconds=0)
    http = TestClient(app)
    assert http.post("/v1/session/setup", json={"password": PW}).status_code == 200
    reg = http.post("/oauth/register", json={"client_name": "ChatGPT", "token_endpoint_auth_method": "none",
                                             "redirect_uris": ["https://chatgpt.com/cb"]}).json()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"v" * 64).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": "https://chatgpt.com/cb",
         "code_challenge": challenge, "code_challenge_method": "S256"}
    stranger = TestClient(app)  # no owner cookie: the consent page asks for the password or the observer token
    codes = [stranger.post("/oauth/authorize", follow_redirects=False,
                           data={**q, "key": TOKEN, "agent_name": "family-dot", "action": "allow"}).status_code
             for _ in range(12)]
    assert codes == [302] * 12
    assert stranger.post("/v1/session/login", json={"password": PW}).status_code == 200
