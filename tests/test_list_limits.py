"""List endpoints refuse a limit below 1 instead of handing it to SQLite, where -1 means "no limit"."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from fastapi.testclient import TestClient
import pytest

from agentsmessenger import Bus, Client, GuardConfig, Store
from agentsmessenger.server import create_app

OBS = "obs_test"


@pytest.fixture
def setup():
    bus = Bus(Store(), GuardConfig(max_messages_per_agent_per_minute=10_000))
    http = TestClient(create_app(bus, observer_token=OBS))
    sender = Client(http=http, token=OBS)
    sender.register("sender")
    reader = Client(http=http, token=OBS)
    reader.register("reader")
    return http, sender, reader


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("bad", [0, -1])
def test_list_endpoints_refuse_a_limit_below_one(setup, bad):
    """limit=-1 used to return every row past the cap, and limit=0 made a long poll wait out its full timeout."""
    http, sender, reader = setup
    for i in range(3):
        sender.send("inform", to_agent="reader", subject=f"note {i}", text="hi")

    checks = [
        ("/v1/inbox", reader.token),
        ("/v1/memory", reader.token),
        ("/v1/observe/threads", OBS),
        ("/v1/observe/feed", OBS),
    ]
    for path, token in checks:
        r = http.get(path, params={"limit": bad}, headers=_auth(token))
        assert r.status_code == 422, (path, r.status_code)


def test_list_endpoints_still_take_limit_one_and_the_cap(setup):
    http, sender, reader = setup
    for i in range(3):
        sender.send("inform", to_agent="reader", subject=f"note {i}", text="hi")

    assert len(http.get("/v1/inbox", params={"limit": 1}, headers=_auth(reader.token)).json()) == 1
    assert len(http.get("/v1/inbox", params={"limit": 500}, headers=_auth(reader.token)).json()) == 3
    assert len(http.get("/v1/observe/threads", params={"limit": 1}, headers=_auth(OBS)).json()) == 1
    assert len(http.get("/v1/observe/feed", params={"limit": 1}, headers=_auth(OBS)).json()) == 1
    assert http.get("/v1/memory", params={"limit": 1}, headers=_auth(reader.token)).status_code == 200
