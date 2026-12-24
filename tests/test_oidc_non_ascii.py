"""Company sign-in: a member cookie or an ID token nonce with non-ASCII characters is refused, not a server error.

hmac.compare_digest raises TypeError when either str argument has a non-ASCII character. Starlette reads the Cookie
header as Latin-1, so a cookie byte above 0x7F reached it from Members.session, and a nonce claim with such a character
reached it from validate_claims; both now compare UTF-8 bytes and answer "no".
"""

import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.oidc import COOKIE, Members, OIDCConfig, OIDCError, validate_claims
from agentsmessenger.server import create_app

ISSUER = "https://idp.example"
CLIENT = "amsg-test"
OBS = "obs_test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CFG = OIDCConfig(issuer=ISSUER, client_id=CLIENT, client_secret="s3cret", admins=("admin@acme.com",), viewers=("@acme.com",))
DISCOVERY = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token",
             "jwks_uri": f"{ISSUER}/keys", "response_types_supported": ["code"], "subject_types_supported": ["public"],
             "id_token_signing_alg_values_supported": ["RS256"]}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign(payload):
    head = b64(json.dumps({"alg": "RS256", "kid": "r1", "typ": "JWT"}).encode())
    data = f"{head}.{b64(json.dumps(payload).encode())}".encode()
    return f"{data.decode()}.{b64(KEY.sign(data, padding.PKCS1v15(), hashes.SHA256()))}"


def claims(nonce):
    now = int(time.time())
    return {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now, "exp": now + 300, "nonce": nonce,
            "email": "pat@acme.com", "email_verified": True}


class FakeIdP:
    """Discovery, keys and a token endpoint that returns `next_claims`, signed."""

    def __init__(self):
        pub = KEY.public_key().public_numbers()
        self.keys = {"keys": [{"kty": "RSA", "kid": "r1", "use": "sig", "alg": "RS256",
                               "n": b64(pub.n.to_bytes((pub.n.bit_length() + 7) // 8, "big")), "e": b64(pub.e.to_bytes(3, "big"))}]}
        self.next_claims = {}

    def get_json(self, url):
        return {f"{ISSUER}/.well-known/openid-configuration": DISCOVERY, f"{ISSUER}/keys": self.keys}[url]

    def post_form(self, url, data, headers):
        assert url == f"{ISSUER}/token" and data and headers is not None
        return {"access_token": "at", "token_type": "Bearer", "id_token": sign(self.next_claims)}


# ------------------------------------------------------------------ member cookie
@pytest.mark.parametrize("value", ["abc.\u00e9", "abc.sig\xff", "\u00e9.\u00e9", "abc.\u2603"])
def test_a_member_cookie_with_non_ascii_characters_is_no_session(value):
    members = Members(lambda: "secret-1", CFG)
    assert members.session(value) is None


def test_a_good_member_cookie_still_works_and_a_non_ascii_twin_does_not():
    members = Members(lambda: "secret-1", CFG)
    cookie = members.new_session({"sub": "u-1", "email": "pat@acme.com", "name": None, "groups": []})
    assert members.session(cookie)["role"] == "viewer"
    payload, sig = cookie.split(".")
    assert members.session(f"{payload}.{sig[:-1]}\u00e9") is None


# ------------------------------------------------------------------ ID token nonce
@pytest.mark.parametrize("nonce", ["n\u00e9", "\u2603", "n\ud800"])
def test_a_nonce_claim_with_non_ascii_characters_doesnt_belong_to_this_sign_in(nonce):
    with pytest.raises(OIDCError, match="doesn't belong to this sign-in"):
        validate_claims(claims(nonce), CFG, "n1")


def test_a_matching_ascii_nonce_still_passes():
    assert validate_claims(claims("n1"), CFG, "n1")["sub"] == "u-1"


# ------------------------------------------------------------------ over HTTP
def make_app(monkeypatch):
    for key, value in {"AMSG_OIDC_ISSUER": ISSUER, "AMSG_OIDC_CLIENT_ID": CLIENT, "AMSG_OIDC_CLIENT_SECRET": "s3cret",
                       "AMSG_OIDC_ADMINS": "admin@acme.com", "AMSG_OIDC_VIEWERS": "@acme.com"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AMSG_PUBLIC_URL", "http://testserver")
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    idp = FakeIdP()
    app.state.members.provider.http = idp
    return app, idp


def test_api_a_non_ascii_member_cookie_answers_401_not_500(monkeypatch):
    app, _ = make_app(monkeypatch)
    http = TestClient(app, raise_server_exceptions=False)
    bad = {"Cookie": f"{COOKIE}=abc.sig\u00e9".encode("latin-1")}
    assert http.get("/v1/observe/home", headers=bad).status_code == 401
    status = http.get("/v1/oidc/status", headers=bad)
    assert status.status_code == 200 and status.json()["signed_in"] is False


def test_api_a_non_ascii_nonce_refuses_the_sign_in_with_400_not_500(monkeypatch):
    app, idp = make_app(monkeypatch)
    browser = TestClient(app, raise_server_exceptions=False)
    r = browser.get("/v1/oidc/login", follow_redirects=False)
    q = parse_qs(urlsplit(r.headers["location"]).query)
    idp.next_claims = claims(q["nonce"][0] + "\u00e9")
    r = browser.get("/v1/oidc/callback", params={"code": "c0de", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 400 and "doesn't belong to this sign-in" in r.json()["detail"]
    assert COOKIE not in r.cookies
