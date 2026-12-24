"""The OTLP endpoint as shown by GET /v1/observe/otel, and endpoints that can't be used.

An IPv6 host keeps its brackets, and a malformed endpoint turns export off with a reason instead of
stopping the server at start-up or making the status endpoint fail."""

import json

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.otel import OtelConfig, OtelExporter
from agentsmessenger.router import RouterConfig

TRACES = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"


def config(endpoint):
    return OtelConfig.from_env({TRACES: endpoint})


@pytest.mark.parametrize("endpoint, shown", [
    ("http://[::1]:4318/v1/traces", "http://[::1]:4318/v1/traces"),
    ("http://[2001:db8::7]/v1/traces", "http://[2001:db8::7]/v1/traces"),
    ("https://user:pw@[fe80::1%25eth0]:4318/v1/traces?tenant=a#x", "https://[fe80::1%25eth0]:4318/v1/traces"),
    ("http://localhost:4318/v1/traces", "http://localhost:4318/v1/traces"),
    ("https://u:p@ss@cloud.example.com/otel/v1/traces?key=1", "https://cloud.example.com/otel/v1/traces"),
])
def test_public_endpoint_is_a_usable_url_without_credentials(endpoint, shown):
    c = config(endpoint)
    assert c.enabled and c.disabled_reason is None
    assert c.public_endpoint() == shown
    assert "pw" not in shown and "ss@" not in shown


@pytest.mark.parametrize("endpoint", [
    "http://collector:43x8/v1/traces",  # non-numeric port
    "http://collector:99999/v1/traces",  # port out of range
    "http://[::1/v1/traces",  # unbalanced bracket: urlsplit raises
    "http:///v1/traces",  # no host
])
def test_malformed_endpoint_turns_export_off_with_a_reason(endpoint):
    c = config(endpoint)
    assert not c.enabled and c.disabled_reason
    c.public_endpoint()  # never raises


def test_reason_does_not_quote_credentials():
    c = config("http://user:pw@[::1/v1/traces")
    assert not c.enabled and "pw" not in (c.disabled_reason or "")


def test_base_endpoint_with_bad_port_does_not_stop_start_up():
    c = OtelConfig.from_env({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://[::1"})
    assert not c.enabled and c.disabled_reason


def test_status_answers_for_a_config_built_by_hand_with_a_bad_port():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    for endpoint in ("http://collector:99999/v1/traces", "http://[::1/v1/traces"):
        exp = OtelExporter(bus, OtelConfig(endpoint=endpoint), post=lambda *a: 200)
        status = exp.status()  # GET /v1/observe/otel; raised ValueError (a 500) before
        json.dumps(status, default=str)
        assert status["endpoint"] in (endpoint, None)


def test_tick_with_a_malformed_endpoint_does_not_post():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    posts = []
    exp = OtelExporter(bus, config("http://collector:43x8/v1/traces"), post=lambda *a: posts.append(a) or 200)
    out = exp.tick()
    assert out["exported"] == 0 and "not a valid URL" in out["reason"] and not posts
