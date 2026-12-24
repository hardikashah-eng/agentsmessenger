"""A signature segment that isn't valid base64url ends a company sign-in as a refusal, never as a server error."""

import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.oidc import COOKIE, OIDCConfig, OIDCError, Provider, verify_jws
from agentsmessenger.server import create_app

ISSUER = "https://idp.example"
CLIENT = "amsg-test"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
DISCOVERY = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token",
             "jwks_uri": f"{ISSUER}/keys"}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwks():
    pub = KEY.public_key().public_numbers()
    n, e = pub.n.to_bytes((pub.n.bit_length() + 7) // 8, "big"), pub.e.to_bytes(3, "big")
    return {"keys": [{"kty": "RSA", "kid": "r1", "use": "sig", "alg": "RS256", "n": b64(n), "e": b64(e)}]}


def claims(nonce="n1"):
    now = int(time.time())
    return {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now, "exp": now + 300, "nonce": nonce,
            "email": "pat@acme.com", "email_verified": True}


def token(payload, sig_segment=None):
    head = b64(json.dumps({"alg": "RS256", "kid": "r1", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    if sig_segment is None:
        sig_segment = b64(KEY.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    return f"{head}.{body}.{sig_segment}"


# 4n+1 characters can't be base64url; the regex lets them through, so the decoder used to raise binascii.Error.
BAD_SIGNATURES = ["A", "AAAAA", "A" * 341]


@pytest.mark.parametrize("sig", BAD_SIGNATURES, ids=["1-char", "5-char", "341-char"])
def test_a_signature_of_impossible_length_is_a_malformed_token(sig):
    with pytest.raises(OIDCError, match="malformed token"):
        verify_jws(token(claims(), sig), jwks())


def test_a_real_signature_missing_its_last_character_is_a_malformed_token():
    good = token(claims())
    head, body, real = good.split(".")
    assert verify_jws(good, jwks())["sub"] == "u-1"
    assert len(real[:-1]) % 4 == 1  # a 2048-bit RSA signature is 342 characters
    with pytest.raises(OIDCError, match="malformed token"):
        verify_jws(f"{head}.{body}.{real[:-1]}", jwks())


class OneKeyIdP:
    """Discovery and keys for the provider; the token endpoint returns whatever `next_token` holds."""

    def __init__(self):
        self.next_token = ""

    def get_json(self, url):
        return {f"{ISSUER}/.well-known/openid-configuration": DISCOVERY, f"{ISSUER}/keys": jwks()}[url]

    def post_form(self, url, data, headers):
        assert url == DISCOVERY["token_endpoint"] and data["code"] and headers is not None
        return {"id_token": self.next_token}


def test_the_provider_check_refuses_it_as_a_sign_in_error():
    idp = OneKeyIdP()
    provider = Provider(OIDCConfig(issuer=ISSUER, client_id=CLIENT), http=idp)
    with pytest.raises(OIDCError, match="malformed token"):
        provider.check_id_token(token(claims(), "AAAAA"), "n1")


def test_api_the_callback_answers_a_sign_in_error_not_a_500(monkeypatch):
    for key, value in {"AMSG_OIDC_ISSUER": ISSUER, "AMSG_OIDC_CLIENT_ID": CLIENT, "AMSG_OIDC_VIEWERS": "@acme.com",
                       "AMSG_PUBLIC_URL": "http://testserver"}.items():
        monkeypatch.setenv(key, value)
    app = create_app(Bus(Store()), observer_token="obs_test", tick_seconds=0)
    idp = OneKeyIdP()
    app.state.members.provider.http = idp
    browser = TestClient(app, raise_server_exceptions=False)
    r = browser.get("/v1/oidc/login", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    idp.next_token = token(claims(nonce=q["nonce"][0]), "AAAAA")
    r = browser.get("/v1/oidc/callback", params={"code": "c0de", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 400
    assert r.json()["error"] == "sign_in_failed" and "malformed token" in r.json()["detail"]
    assert COOKIE not in r.cookies
