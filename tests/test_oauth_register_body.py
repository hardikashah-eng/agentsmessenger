"""/oauth/register answers a well-formed JSON body that isn't an object with 400 invalid_client_metadata, not a 500."""

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.server import create_app

OBS = "obs_test"
JSON = {"Content-Type": "application/json"}


@pytest.mark.parametrize("body", [
    b'[{"redirect_uris": ["https://app.example/cb"]}]',  # the metadata wrapped in an array
    b"null",
    b'"https://app.example/cb"',
    b"42",
    b"true",
])
def test_register_refuses_a_body_that_isnt_a_json_object(body):
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app, raise_server_exceptions=False) as http:
        r = http.post("/oauth/register", content=body, headers=JSON)
        assert r.status_code == 400, r.text
        assert r.json()["error"] == "invalid_client_metadata"
        assert "JSON object" in r.json()["error_description"]
        assert r.headers["cache-control"] == "no-store"


def test_register_still_refuses_a_body_that_isnt_json():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app, raise_server_exceptions=False) as http:
        r = http.post("/oauth/register", content=b"{not json", headers=JSON)
        assert r.status_code == 400 and r.json() == {"error": "invalid_client_metadata", "error_description": "body must be JSON"}


def test_register_still_accepts_an_object():
    app = create_app(Bus(Store()), observer_token=OBS, tick_seconds=0)
    with TestClient(app) as http:
        r = http.post("/oauth/register", json={"client_name": "Gemini", "token_endpoint_auth_method": "none",
                                               "redirect_uris": ["https://gemini.example/cb"]})
        assert r.status_code == 201 and r.json()["client_name"] == "Gemini" and "client_secret" not in r.json()
