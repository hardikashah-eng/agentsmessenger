"""A collector that doesn't answer with HTTP is an export failure, not an exception that escapes the exporter.

urllib wraps socket errors in URLError, but a reply that isn't HTTP (a bad status line from something else listening on
the port, more than 100 headers) or a URL http.client rejects (a non-numeric port) raises http.client.HTTPException,
which isn't an OSError. post_json let those through, so tick() skipped its backoff and left last_error unset (the
server's ticker logged a traceback and hit the endpoint again on every tick), and a backfill answered 500, not 502.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import logging
import socket
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.otel import ExportError, OtelConfig, OtelExporter, post_json
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}

NOT_HTTP = b"SSH-2.0-OpenSSH_9.6\r\n"
TOO_MANY_HEADERS = b"HTTP/1.1 200 OK\r\n" + b"X-Filler: 1\r\n" * 120 + b"\r\n"


def one_reply(raw: bytes) -> str:
    """A local endpoint that answers one request with these exact bytes, then hangs up. Returns its URL."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(5)  # the thread ends even if nothing ever connects

    def answer() -> None:
        with server:
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(raw)

    threading.Thread(target=answer, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}/v1/traces"


def ask(bus):
    """One new envelope for the exporter to send."""
    if bus.store.get_agent("writer") is None:
        bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    return bus.send(None, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"),
                                     subject="Write the launch note", text="a short one"))


@pytest.fixture(autouse=True)
def no_http_proxy(monkeypatch):
    """urllib would hand every request to an HTTP proxy from the environment; these talk to the endpoint itself."""
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def bus():
    return Bus(Store(), router=RouterConfig(verify=False))


@pytest.mark.parametrize("raw", [pytest.param(NOT_HTTP, id="not-http"), pytest.param(TOO_MANY_HEADERS, id="too-many-headers")])
def test_post_json_turns_a_reply_that_is_not_http_into_an_export_error(raw):
    with pytest.raises(ExportError, match="did not answer with valid HTTP"):
        post_json(one_reply(raw), b"{}", {}, 3.0)


def test_post_json_turns_a_url_http_client_rejects_into_an_export_error():
    with pytest.raises(ExportError, match="not a valid URL") as e:
        post_json("http://collector.test:port/v1/traces", b"{}", {}, 3.0)
    assert "collector.test" not in str(e.value)  # the host isn't echoed back


def test_tick_backs_off_and_records_the_error(bus):
    now = [datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)]
    exp = OtelExporter(bus, OtelConfig(endpoint=one_reply(NOT_HTTP)), clock=lambda: now[0])
    assert exp.tick()["reason"] == "started"  # sets the cursor without posting, so the endpoint still waits
    start = exp.cursor()
    ask(bus)
    out = exp.tick()
    assert out["exported"] == 0 and "did not answer with valid HTTP" in out["error"]
    assert exp.cursor() == start and exp.failures == 1
    assert exp.retry_at == now[0] + timedelta(seconds=5)
    assert exp.status()["last_error"] == out["error"]
    assert exp.tick()["reason"] == "waiting to retry after an error"  # no second post until the backoff ends


def test_safe_tick_logs_a_warning_not_a_traceback(bus, caplog):
    exp = OtelExporter(bus, OtelConfig(endpoint=one_reply(NOT_HTTP)))
    exp.tick()
    ask(bus)
    with caplog.at_level(logging.WARNING, logger="agentsmessenger.otel"):
        exp.safe_tick()
    assert [r.levelno for r in caplog.records if r.name == "agentsmessenger.otel"] == [logging.WARNING]


def test_backfill_to_a_collector_that_is_not_http_is_a_502(bus):
    app = create_app(bus, observer_token=OBS, tick_seconds=0)
    tid = ask(bus).thread_id
    app.state.otel.config = OtelConfig(endpoint=one_reply(NOT_HTTP))
    r = TestClient(app).post("/v1/observe/otel/export", json={"thread_id": tid}, headers=H)
    assert r.status_code == 502 and "did not answer with valid HTTP" in r.json()["detail"]
    assert app.state.otel.status()["last_error"]
