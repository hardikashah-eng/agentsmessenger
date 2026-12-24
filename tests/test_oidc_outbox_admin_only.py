"""Company sign-in: the notification outbox holds the owner's e-mail address, so only admins may read it, like the settings."""

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.notify import NotifyPrefs
from agentsmessenger.oidc import ADMIN_READS, COOKIE, Members, OIDCConfig, required_role
from agentsmessenger.server import create_app

OUTBOX = "/v1/observe/notifications/outbox"
SETTINGS = "/v1/observe/notifications/settings"
OWNER_EMAIL = "owner@example.com"
CFG = OIDCConfig(issuer="https://idp.example", client_id="amsg-test", admins=("admin@acme.com",),
                 approvers=("group:leads",), viewers=("@acme.com",))
VIEWER = {"sub": "u-1", "email": "pat@acme.com", "name": None, "groups": []}
APPROVER = {"sub": "u-2", "email": "lee@acme.com", "name": None, "groups": ["leads"]}
ADMIN = {"sub": "u-3", "email": "admin@acme.com", "name": None, "groups": []}
OBS = "obs_test"


def get(path, cookie, method="GET"):
    scope = {"type": "http", "method": method, "path": path, "headers": [(b"cookie", f"{COOKIE}={cookie}".encode())],
             "query_string": b"", "scheme": "http", "server": ("testserver", 80)}
    return Request(scope)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_reading_the_outbox_needs_admin_like_the_settings(method):
    assert OUTBOX in ADMIN_READS
    assert required_role(method, OUTBOX) == required_role(method, SETTINGS) == "admin"
    assert required_role(method, "/v1/observe/home") == "viewer"


@pytest.mark.parametrize("ident", [VIEWER, APPROVER], ids=["viewer", "approver"])
def test_viewers_and_approvers_are_refused_the_outbox(ident):
    members = Members(lambda: "secret-1", CFG)
    cookie = members.new_session(ident)
    with pytest.raises(HTTPException) as refused:
        members.allows(get(OUTBOX, cookie))
    assert refused.value.status_code == 403
    assert members.allows(get("/v1/observe/home", cookie))


def test_an_admin_still_reads_the_outbox():
    members = Members(lambda: "secret-1", CFG)
    assert members.allows(get(OUTBOX, members.new_session(ADMIN)))


# ------------------------------------------------------------------ the route, with the owner's address in it
def make_app(monkeypatch):
    for key, value in {"AMSG_OIDC_ISSUER": CFG.issuer, "AMSG_OIDC_CLIENT_ID": CFG.client_id,
                       "AMSG_OIDC_ADMINS": "admin@acme.com", "AMSG_OIDC_APPROVERS": "group:leads",
                       "AMSG_OIDC_VIEWERS": "@acme.com"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AMSG_PUBLIC_URL", "http://testserver")
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    digest = {"id": "ntf_test", "at": "2026-12-24T10:00:00+00:00", "title": "1 thing is waiting on you", "items": [],
              "waiting": 1, "url": "/"}
    app.state.notifier.deliver(NotifyPrefs(enabled=True, email=OWNER_EMAIL), digest)
    return app


def member(app, ident):
    browser = TestClient(app)
    browser.cookies.set(COOKIE, app.state.members.new_session(ident))
    return browser


def test_api_the_owners_address_stays_out_of_a_viewers_reach(monkeypatch):
    app = make_app(monkeypatch)
    box = TestClient(app).get(OUTBOX, headers={"Authorization": f"Bearer {OBS}"})
    assert box.status_code == 200 and box.json()[0]["to"] == OWNER_EMAIL  # what the owner sees, address and all
    for ident in (VIEWER, APPROVER):
        browser = member(app, ident)
        assert browser.get("/v1/observe/home").status_code == 200
        assert browser.get(SETTINGS).status_code == 403
        r = browser.get(OUTBOX)
        assert r.status_code == 403 and OWNER_EMAIL not in r.text
    admin = member(app, ADMIN)
    assert admin.get(OUTBOX).status_code == 200 and admin.get(OUTBOX).json()[0]["to"] == OWNER_EMAIL
