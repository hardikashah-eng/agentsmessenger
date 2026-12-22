"""The owner's session: a copied cookie can't change the password, and signing out ends every cookie."""

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.owner import Owner
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

PW = "correct horse battery"
NEW_PW = "a brand new password"
CSRF = {"X-AMSG": "1"}


def owner_with_password() -> Owner:
    owner = Owner(Store(":memory:"))
    owner.set_password(PW)
    return owner


def test_change_password_needs_the_current_one():
    owner = owner_with_password()
    cookie = owner.new_session()
    assert owner.change_password("not the password", NEW_PW) is False
    assert owner.check_password(PW) and not owner.check_password(NEW_PW)
    assert owner.valid_session(cookie)  # a refused change signs nobody out

    assert owner.change_password(PW, NEW_PW) is True
    assert owner.check_password(NEW_PW) and not owner.check_password(PW)
    assert not owner.valid_session(cookie)


def test_sign_out_everywhere_ends_cookies_issued_before():
    owner = owner_with_password()
    copied = owner.new_session()
    secret = owner.store.get_setting("session_secret")
    assert owner.valid_session(copied)
    owner.sign_out_everywhere()
    assert not owner.valid_session(copied)
    assert owner.store.get_setting("session_secret") == secret  # other cookies signed with it are left alone
    assert owner.valid_session(owner.new_session())


def signed_in_client() -> TestClient:
    app = create_app(Bus(Store(":memory:"), router=RouterConfig()), tick_seconds=0)
    http = TestClient(app)
    assert http.post("/v1/session/setup", json={"password": PW}).status_code == 200
    return http


def test_password_change_over_http_needs_the_current_password():
    http = signed_in_client()
    bare = http.post("/v1/session/password", json={"password": NEW_PW}, headers=CSRF)
    assert bare.status_code == 422
    wrong = http.post("/v1/session/password", json={"current_password": "guess", "password": NEW_PW}, headers=CSRF)
    assert wrong.status_code == 403
    assert http.get("/v1/session").json()["signed_in"] is True  # a refused change signs nobody out

    ok = http.post("/v1/session/password", json={"current_password": PW, "password": NEW_PW}, headers=CSRF)
    assert ok.status_code == 200
    assert http.get("/v1/session").json()["signed_in"] is True  # the browser that changed it gets a new cookie
    assert http.post("/v1/session/login", json={"password": NEW_PW}).status_code == 200


def test_logout_ends_a_copied_cookie():
    http = signed_in_client()
    stolen = {"Cookie": "amsg_session=" + http.cookies.get("amsg_session")}
    thief = TestClient(http.app)
    assert thief.get("/v1/session", headers=stolen).json()["signed_in"] is True

    http.post("/v1/session/logout", headers=CSRF)
    assert http.get("/v1/session").json()["signed_in"] is False
    assert thief.get("/v1/session", headers=stolen).json()["signed_in"] is False


def test_logout_without_the_header_only_clears_the_callers_cookie():
    http = signed_in_client()
    stranger = TestClient(http.app)
    stranger.post("/v1/session/logout")
    assert http.get("/v1/session").json()["signed_in"] is True
