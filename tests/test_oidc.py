"""Company sign-in (OpenID Connect): ID token checks, roles, sessions, and the routes with a fake provider."""

import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.oidc import (
    COOKIE, Members, OIDCConfig, OIDCError, Provider, UnknownKey, Flows, identity, pkce_challenge, required_role, role_for,
    validate_claims, validate_discovery, verify_jws,
)
from agentsmessenger.server import create_app

ISSUER = "https://idp.example"
CLIENT = "amsg-test"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
CFG = OIDCConfig(issuer=ISSUER, client_id=CLIENT, client_secret="s3cret:/x", admins=("admin@acme.com",),
                 approvers=("group:leads",), viewers=("@acme.com",))
DISCOVERY = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token",
             "jwks_uri": f"{ISSUER}/keys", "response_types_supported": ["code"], "subject_types_supported": ["public"],
             "id_token_signing_alg_values_supported": ["RS256", "ES256"]}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def num(n, size=None):
    return b64(n.to_bytes(size or (n.bit_length() + 7) // 8, "big"))


def rsa_jwk(key, kid="r1"):
    pub = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256", "n": num(pub.n), "e": num(pub.e)}


def ec_jwk(key, kid="e1"):
    pub = key.public_key().public_numbers()
    return {"kty": "EC", "kid": kid, "crv": "P-256", "x": num(pub.x, 32), "y": num(pub.y, 32)}


def sign(payload, key=RSA_KEY, alg="RS256", kid="r1", header=None):
    head = b64(json.dumps(header or {"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    data = f"{head}.{body}".encode()
    if alg == "RS256":
        sig = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    elif alg == "ES256":
        r, s = decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    else:
        sig = b""
    return f"{head}.{body}.{b64(sig)}"


def claims(nonce="n1", **over):
    now = int(time.time())
    out = {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": now, "exp": now + 300, "nonce": nonce,
           "email": "pat@acme.com", "email_verified": True}
    out.update(over)
    return {k: v for k, v in out.items() if v is not None}


class FakeIdP:
    """The provider's discovery, keys and token endpoint; the token endpoint returns `next_claims`, signed."""

    def __init__(self, keys=None):
        self.keys = keys or {"keys": [rsa_jwk(RSA_KEY), ec_jwk(EC_KEY)]}
        self.discovery = dict(DISCOVERY)
        self.next_claims = {}
        self.posts = []
        self.gets = []

    def get_json(self, url):
        self.gets.append(url)
        return {f"{ISSUER}/.well-known/openid-configuration": self.discovery, f"{ISSUER}/keys": self.keys}[url]

    def post_form(self, url, data, headers):
        self.posts.append((url, data, headers))
        return {"access_token": "at", "token_type": "Bearer", "id_token": sign(self.next_claims)}


# ------------------------------------------------------------------ ID tokens
def test_rs256_and_es256_tokens_verify_against_the_published_keys():
    jwks = {"keys": [rsa_jwk(RSA_KEY), ec_jwk(EC_KEY)]}
    assert verify_jws(sign(claims()), jwks)["sub"] == "u-1"
    assert verify_jws(sign(claims(), EC_KEY, "ES256", "e1"), jwks)["email"] == "pat@acme.com"


def test_a_changed_payload_or_a_key_from_elsewhere_fails():
    jwks = {"keys": [rsa_jwk(RSA_KEY)]}
    head, _, sig = sign(claims()).split(".")
    forged = f"{head}.{b64(json.dumps(claims(sub='admin')).encode())}.{sig}"
    with pytest.raises(OIDCError, match="signature"):
        verify_jws(forged, jwks)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(OIDCError, match="signature"):
        verify_jws(sign(claims(), other), jwks)


@pytest.mark.parametrize("alg", ["none", "HS256", "RS512"])
def test_none_and_hmac_and_unlisted_algorithms_are_refused(alg):
    token = sign(claims(), alg=alg, header={"alg": alg, "kid": "r1"})
    with pytest.raises(OIDCError, match="algorithm"):
        verify_jws(token, {"keys": [rsa_jwk(RSA_KEY)]})


def test_short_rsa_keys_and_malformed_tokens_are_refused():
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    with pytest.raises(OIDCError, match="signature"):
        verify_jws(sign(claims(), weak), {"keys": [rsa_jwk(weak)]})
    for bad in ("a.b", "x.y.z", "", "e30.e30.e30.e30"):
        with pytest.raises(OIDCError):
            verify_jws(bad, {"keys": [rsa_jwk(RSA_KEY)]})
    with pytest.raises(OIDCError, match="extensions"):
        verify_jws(sign(claims(), header={"alg": "RS256", "kid": "r1", "crit": ["exp"]}), {"keys": [rsa_jwk(RSA_KEY)]})


def test_an_unknown_key_id_refetches_the_keys_once():
    with pytest.raises(UnknownKey):
        verify_jws(sign(claims(), kid="new"), {"keys": [rsa_jwk(RSA_KEY)]})
    idp = FakeIdP(keys={"keys": [rsa_jwk(RSA_KEY, kid="old")]})
    ticks = iter(range(0, 100_000, 100))
    provider = Provider(CFG, http=idp, clock=lambda: next(ticks))
    provider.jwks()
    idp.keys = {"keys": [rsa_jwk(RSA_KEY, kid="new")]}  # the provider rotated its keys
    assert provider.check_id_token(sign(claims(), kid="new"), "n1")["sub"] == "u-1"
    assert idp.gets.count(f"{ISSUER}/keys") == 2


@pytest.mark.parametrize("over, why", [
    ({"iss": "https://evil.example"}, "issuer"),
    ({"aud": "someone-else"}, "meant for this"),
    ({"aud": [CLIENT, "other-app"]}, "other applications"),
    ({"azp": "other-app"}, "different application"),
    ({"exp": int(time.time()) - 600}, "expired"),
    ({"iat": int(time.time()) + 3600}, "unexpected time"),
    ({"iat": int(time.time()) - 7200}, "unexpected time"),
    ({"nonce": "replayed"}, "this sign-in"),
    ({"sub": ""}, "no user"),
])
def test_id_token_claims_are_checked(over, why):
    with pytest.raises(OIDCError, match=why):
        validate_claims(claims(**over), CFG, nonce="n1")


def test_good_claims_pass_including_a_list_audience_and_matching_azp():
    assert validate_claims(claims(aud=[CLIENT], azp=CLIENT), CFG, nonce="n1")["sub"] == "u-1"


def test_discovery_must_name_the_same_issuer_and_https_endpoints():
    assert validate_discovery(dict(DISCOVERY), ISSUER)["jwks_uri"].endswith("/keys")
    with pytest.raises(OIDCError, match="different issuer"):
        validate_discovery({**DISCOVERY, "issuer": "https://idp.example/"}, ISSUER)
    with pytest.raises(OIDCError, match="token_endpoint"):
        validate_discovery({**DISCOVERY, "token_endpoint": "http://idp.example/token"}, ISSUER)
    local = "http://localhost:8080"
    doc = {"issuer": local, "authorization_endpoint": f"{local}/a", "token_endpoint": f"{local}/t", "jwks_uri": f"{local}/k"}
    assert validate_discovery(doc, local)["issuer"] == local


# ------------------------------------------------------------------ roles
def test_the_highest_matching_role_wins_and_strangers_get_none():
    assert role_for(CFG, "admin@acme.com", set()) == "admin"
    assert role_for(CFG, "pat@acme.com", {"Leads"}) == "approver"
    assert role_for(CFG, "Pat@Acme.com", set()) == "viewer"
    assert role_for(CFG, "pat@acme.com.evil.example", set()) is None
    assert role_for(CFG, "pat@notacme.com", set()) is None
    assert role_for(CFG, None, set()) is None


def test_unverified_email_doesnt_count_and_only_rule_groups_are_kept():
    ident = identity(claims(email="admin@acme.com", email_verified=False, groups=["leads", "everyone", 7]), CFG)
    assert ident["email"] is None and ident["groups"] == ["leads"]
    assert role_for(CFG, ident["email"], set(ident["groups"])) == "approver"
    assert identity(claims(email_verified="true"), CFG)["email"] == "pat@acme.com"


@pytest.mark.parametrize("method, path, role", [
    ("GET", "/v1/observe/home", "viewer"),
    ("GET", "/v1/threads/t1", "viewer"),
    ("GET", "/v1/observe/notifications/settings", "admin"),
    ("POST", "/v1/observe/threads/t1/verdict", "approver"),
    ("POST", "/v1/observe/threads/t1/signoff", "approver"),
    ("POST", "/v1/observe/threads/t1/messages", "approver"),
    ("POST", "/v1/observe/threads/t1/pause", "approver"),
    ("POST", "/v1/observe/threads/t1/resume", "admin"),
    ("POST", "/v1/observe/tasks", "admin"),
    ("PUT", "/v1/observe/caps", "admin"),
    ("DELETE", "/v1/memory/m1", "admin"),
    ("POST", "/v1/observe/threads/t1/verdict/extra", "admin"),
])
def test_each_request_needs_the_least_role_that_should_make_it(method, path, role):
    assert required_role(method, path) == role


# ------------------------------------------------------------------ sessions and flows
def test_session_cookie_round_trips_and_its_role_follows_the_current_rules():
    members = Members(lambda: "secret-1", CFG)
    cookie = members.new_session({"sub": "u-1", "email": "pat@acme.com", "name": None, "groups": ["leads"]})
    assert members.session(cookie)["role"] == "approver"
    stricter = OIDCConfig(issuer=ISSUER, client_id=CLIENT, admins=("admin@acme.com",))
    assert Members(lambda: "secret-1", stricter).session(cookie) is None  # taken off the lists: signed out
    assert Members(lambda: "secret-2", CFG).session(cookie) is None  # owner changed the password: signed out
    payload, sig = cookie.split(".")
    assert members.session(f"{payload}x.{sig}") is None
    assert members.session(cookie, now=time.time() + 13 * 3600) is None
    assert Members(lambda: "secret-1", None).session(cookie) is None


def test_a_sign_in_flow_is_used_once_and_only_by_the_browser_that_started_it():
    flows = Flows()
    state = flows.start("browser-a")[0]
    with pytest.raises(OIDCError, match="another browser"):
        flows.finish(state, "browser-b")
    state, nonce, verifier = flows.start("browser-a")
    assert flows.finish(state, "browser-a") == (nonce, verifier)
    with pytest.raises(OIDCError, match="unknown, used or expired"):
        flows.finish(state, "browser-a")


def test_provider_builds_a_pkce_request_and_swaps_the_code_with_basic_auth():
    idp = FakeIdP()
    provider = Provider(CFG, http=idp)
    url = provider.authorize_url("https://m.example/v1/oidc/callback", "st", "nn", "v" * 50)
    q = parse_qs(urlsplit(url).query)
    assert url.startswith(f"{ISSUER}/authorize?") and q["code_challenge"] == [pkce_challenge("v" * 50)]
    assert q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"] and q["nonce"] == ["nn"]
    idp.next_claims = claims()
    provider.exchange("c0de", "https://m.example/v1/oidc/callback", "v" * 50)
    _, data, headers = idp.posts[-1]
    assert data["code_verifier"] == "v" * 50 and "client_secret" not in data
    assert base64.b64decode(headers["Authorization"][6:]).decode() == "amsg-test:s3cret%3A%2Fx"
    idp.discovery["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    post_only = Provider(CFG, http=idp)
    post_only.exchange("c0de", "https://m.example/v1/oidc/callback", "v" * 50)
    assert idp.posts[-1][1]["client_secret"] == "s3cret:/x" and not idp.posts[-1][2]


def test_pkce_challenge_matches_rfc_7636_appendix_b():
    assert pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_off_unless_issuer_and_client_id_are_set(monkeypatch):
    for key in ("AMSG_OIDC_ISSUER", "AMSG_OIDC_CLIENT_SECRET", "AMSG_OIDC_SCOPES"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AMSG_OIDC_CLIENT_ID", CLIENT)
    assert OIDCConfig.from_env() is None
    monkeypatch.setenv("AMSG_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("AMSG_OIDC_VIEWERS", " @Acme.com , ")
    cfg = OIDCConfig.from_env()
    assert cfg.client_secret is None and cfg.viewers == ("@acme.com",) and cfg.scopes == "openid email profile"


# ------------------------------------------------------------------ routes (fake provider)
OBS = "obs_test"
AUTH = {"Authorization": f"Bearer {OBS}"}
ACT = {"X-AMSG": "1"}


def make_app(monkeypatch):
    for key, value in {"AMSG_OIDC_ISSUER": ISSUER, "AMSG_OIDC_CLIENT_ID": CLIENT, "AMSG_OIDC_CLIENT_SECRET": "s3cret",
                       "AMSG_OIDC_ADMINS": "admin@acme.com", "AMSG_OIDC_APPROVERS": "group:leads",
                       "AMSG_OIDC_VIEWERS": "@acme.com"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AMSG_PUBLIC_URL", "http://testserver")
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    idp = FakeIdP()
    app.state.members.provider.http = idp
    return app, idp


def sign_in(app, idp, **over):
    browser = TestClient(app)
    r = browser.get("/v1/oidc/login", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["redirect_uri"] == ["http://testserver/v1/oidc/callback"]
    idp.next_claims = claims(nonce=q["nonce"][0], **over)
    r = browser.get("/v1/oidc/callback", params={"code": "c0de", "state": q["state"][0]}, follow_redirects=False)
    return browser, r


def a_thread(app):
    http = TestClient(app)
    user, coder = Client(http=http, token=OBS), Client(http=http, token=OBS)
    user.register("user", [])
    coder.register("coder", ["code.task"])
    return user.request("code.task", {"task": "add(a, b)"})["thread_id"]


def test_api_a_viewer_reads_but_cant_act(monkeypatch):
    app, idp = make_app(monkeypatch)
    browser, r = sign_in(app, idp)
    assert r.status_code == 302 and r.headers["location"] == "/" and browser.cookies.get(COOKIE)
    status = browser.get("/v1/oidc/status").json()
    assert status["signed_in"] and status["role"] == "viewer" and status["email"] == "pat@acme.com"
    assert browser.get("/v1/observe/home").status_code == 200
    assert browser.get("/v1/observe/notifications/settings").status_code == 403
    tid = a_thread(app)
    assert browser.get(f"/v1/threads/{tid}").status_code == 200
    assert browser.post(f"/v1/observe/threads/{tid}/pause", json={}, headers=ACT).status_code == 403
    assert browser.get("/v1/session/api-key").status_code == 401  # the observer token stays the owner's


def test_api_an_approver_pauses_a_thread_but_cant_set_up_work(monkeypatch):
    app, idp = make_app(monkeypatch)
    browser, _ = sign_in(app, idp, groups=["leads"])
    tid = a_thread(app)
    assert browser.post(f"/v1/observe/threads/{tid}/pause", json={}).status_code == 401  # no X-AMSG: not our page
    r = browser.post(f"/v1/observe/threads/{tid}/pause", json={"reason": "check first"}, headers=ACT)
    assert r.status_code == 200 and r.json()["state"] == "paused"
    assert browser.put("/v1/observe/signoff", json={"kinds": ["code"]}, headers=ACT).status_code == 403
    assert browser.post(f"/v1/observe/threads/{tid}/resume", headers=ACT).status_code == 403


def test_api_an_admin_changes_settings_and_signs_out(monkeypatch):
    app, idp = make_app(monkeypatch)
    browser, _ = sign_in(app, idp, email="admin@acme.com")
    r = browser.put("/v1/observe/signoff", json={"kinds": ["code"]}, headers=ACT)
    assert r.status_code == 200 and r.json()["kinds"] == ["code"]
    assert browser.post("/v1/oidc/logout").status_code == 200
    assert browser.get("/v1/observe/home").status_code == 401


def test_api_refused_sign_ins(monkeypatch):
    app, idp = make_app(monkeypatch)
    _, r = sign_in(app, idp, email="stranger@other.example")
    assert r.status_code == 403 and "no role" in r.json()["detail"]
    _, r = sign_in(app, idp, aud="someone-else")
    assert r.status_code == 400 and COOKIE not in r.cookies
    browser = TestClient(app)
    r = browser.get("/v1/oidc/login", follow_redirects=False)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    other_browser = TestClient(app)  # a link sent to someone else can't finish the sign-in
    assert other_browser.get("/v1/oidc/callback", params={"code": "c", "state": state}).status_code == 400
    assert browser.get("/v1/oidc/callback", params={"error": "access_denied"}).status_code == 400


def test_api_off_by_default(monkeypatch):
    monkeypatch.delenv("AMSG_OIDC_ISSUER", raising=False)
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    http = TestClient(app)
    assert http.get("/v1/oidc/status").json() == {"enabled": False, "login_url": None, "signed_in": False, "role": None,
                                                  "email": None, "name": None}
    assert http.get("/v1/oidc/login", follow_redirects=False).status_code == 404
    assert http.get("/v1/observe/home", headers=AUTH).status_code == 200
