"""OpenTelemetry spans per envelope: span shape, GenAI conventions, live export and the observer API."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.otel import (
    CURSOR_KEY, STATUS_ERROR, STATUS_OK, ExportError, OtelConfig, OtelExporter, check_genai, span_id, trace_id, unix_nanos,
)
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
ON = OtelConfig(endpoint="http://collector.test:4318/v1/traces", headers={"Authorization": "Basic abc"})


class Collector:
    """Stands in for an OTLP endpoint: keeps every request, or fails while `down` is set."""

    def __init__(self):
        self.posts = []
        self.down = False

    def __call__(self, url, body, headers, timeout):
        if self.down:
            raise ExportError("could not reach the OTLP endpoint: connection refused")
        self.posts.append({"url": url, "doc": json.loads(body), "headers": dict(headers), "timeout": timeout})
        return 200

    def spans(self):
        return [s for p in self.posts for rs in p["doc"]["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


def attrs(span):
    out = {}
    for a in span["attributes"]:
        v = a["value"]
        out[a["key"]] = next(iter(v.values()))
    return out


@pytest.fixture
def bus():
    return Bus(Store(), router=RouterConfig(verify=False))


def run_task(bus, fail=False):
    """The owner asks; the writer claims, reports progress, then delivers (or errors) and closes the thread."""
    writer = bus.store.get_agent("writer") or bus.register(AgentCard(name="writer", capabilities=["text.write"], vendor="Anthropic"))[0]
    ask = bus.send(None, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"),
                                    subject="Write the launch note", text="secret launch date is May 3"))
    tid = ask.thread_id
    bus.claim(writer, tid)
    bus.send(writer, EnvelopeIn(intent=Intent.inform, thread_id=tid, text="drafting", in_reply_to=ask.seq))
    if fail:
        bus.send(writer, EnvelopeIn(intent=Intent.error, thread_id=tid, payload={"code": "tool_timeout"}, in_reply_to=ask.seq))
        bus.set_state(writer, tid, ThreadState.failed)
    else:
        bus.send(writer, EnvelopeIn(intent=Intent.result, thread_id=tid, text="Here it is", in_reply_to=ask.seq,
                                    cost_usd=0.02, tokens_used=900))
        bus.set_state(writer, tid, ThreadState.done)
    return tid, ask, writer


def test_ids_are_stable_hex_and_distinct():
    assert trace_id("thr_1") == trace_id("thr_1") and len(trace_id("thr_1")) == 32
    assert span_id("thr_1") != span_id("thr_1", 1) != span_id("thr_2", 1)
    assert all(len(span_id("thr_1", n)) == 16 for n in (None, 1, 99))
    int(trace_id("thr_1"), 16)


def test_unix_nanos_is_exact():
    dt = datetime(2026, 12, 21, 10, 0, 0, 123456, tzinfo=timezone.utc)
    assert unix_nanos(dt) == "1797847200123456000"
    assert unix_nanos(dt.replace(tzinfo=None)) == unix_nanos(dt)


def test_thread_becomes_one_trace_that_passes_the_genai_checks(bus):
    tid, ask, _ = run_task(bus)
    doc = OtelExporter(bus, ON).thread_request(tid)
    assert not check_genai(doc)
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert {s["traceId"] for s in spans} == {trace_id(tid)}
    root = spans[0]
    assert root["parentSpanId"] == "" and root["spanId"] == span_id(tid) and root["status"]["code"] == STATUS_OK
    ra = attrs(root)
    assert ra["gen_ai.conversation.id"] == tid and ra["amsg.thread.state"] == "done" and ra["amsg.thread.owner"] == "writer"
    assert "amsg.thread.subject" not in ra  # content stays out unless asked for
    agent_spans = [s for s in spans if attrs(s).get("gen_ai.operation.name") == "invoke_agent"]
    assert [s["name"] for s in agent_spans] == ["invoke_agent writer", "invoke_agent writer"]
    result = agent_spans[-1]
    a = attrs(result)
    assert a["gen_ai.agent.name"] == "writer" and a["gen_ai.provider.name"] == "anthropic"
    assert a["amsg.envelope.intent"] == "result" and a["amsg.envelope.tokens_used"] == "900" and a["amsg.envelope.cost_usd"] == 0.02
    # The reply hangs under the request it answers, and spans from the request to the reply.
    assert result["parentSpanId"] == span_id(tid, ask.seq)
    assert result["startTimeUnixNano"] == unix_nanos(ask.created_at) and int(result["endTimeUnixNano"]) >= int(result["startTimeUnixNano"])
    system = [s for s in spans[1:] if attrs(s)["amsg.envelope.sender_kind"] == "system"]
    assert {s["name"] for s in system} >= {"system routed", "system claimed"}
    assert all(s["parentSpanId"] == span_id(tid) for s in system)
    assert not any("text" in k or "payload" in k for s in spans for k in attrs(s))


def test_content_is_sent_only_when_asked(bus):
    tid, _, _ = run_task(bus)
    doc = OtelExporter(bus, ON).thread_request(tid, content=True)
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert attrs(spans[0])["amsg.thread.subject"] == "Write the launch note"
    assert any(attrs(s).get("amsg.envelope.text") == "secret launch date is May 3" for s in spans)


def test_an_error_is_a_failed_genai_span_with_error_type(bus):
    tid, _, _ = run_task(bus, fail=True)
    doc = OtelExporter(bus, ON).thread_request(tid)
    assert not check_genai(doc)
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    err = next(s for s in spans if attrs(s).get("amsg.envelope.intent") == "error")
    assert err["status"]["code"] == STATUS_ERROR and attrs(err)["error.type"] == "tool_timeout"
    assert spans[0]["status"]["code"] == STATUS_ERROR


def test_check_genai_reports_broken_spans():
    span = {"traceId": "0" * 32, "spanId": "abc", "name": "invoke_agent bob", "kind": 1,
            "startTimeUnixNano": "5", "endTimeUnixNano": "4", "status": {"code": STATUS_ERROR},
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
                           {"key": "gen_ai.agent.name", "value": {"stringValue": "alice"}}]}
    problems = check_genai({"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": [span]}]}]})
    text = " | ".join(problems)
    for expected in ("service.name", "traceId", "spanId", "end >= start", "gen_ai.provider.name",
                     "'invoke_agent {gen_ai.agent.name}'", "error.type"):
        assert expected in text


def test_live_export_starts_at_now_then_sends_new_envelopes_and_the_closed_thread(bus):
    run_task(bus)  # history from before export was turned on
    col = Collector()
    exp = OtelExporter(bus, ON, post=col)
    assert exp.tick()["reason"] == "started" and not col.posts
    assert exp.cursor() == bus.store.max_seq()
    tid, _, _ = run_task(bus)
    out = exp.tick()
    assert out["exported"] > 0 and exp.cursor() == bus.store.max_seq()
    post = col.posts[0]
    assert post["url"] == ON.endpoint and post["headers"] == {"Authorization": "Basic abc"}
    assert not check_genai(post["doc"])
    spans = col.spans()
    assert {s["traceId"] for s in spans} == {trace_id(tid)}  # nothing from the earlier thread
    assert sum(1 for s in spans if s["spanId"] == span_id(tid)) == 1  # the root, once, as the thread closed
    assert exp.tick()["reason"] == "nothing new"


def test_root_span_waits_for_the_thread_to_close(bus):
    col = Collector()
    exp = OtelExporter(bus, ON, post=col)
    exp.tick()
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    ask = bus.send(None, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"), text="go"))
    exp.tick()
    assert all(s["spanId"] != span_id(ask.thread_id) for s in col.spans())
    bus.claim(writer, ask.thread_id)
    bus.set_state(writer, ask.thread_id, ThreadState.done)
    exp.tick()
    assert any(s["spanId"] == span_id(ask.thread_id) for s in col.spans())
    assert all(attrs(s)["gen_ai.conversation.id"] == ask.thread_id for s in col.spans())


def test_failed_export_keeps_the_cursor_and_backs_off(bus):
    now = [datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)]
    col = Collector()
    exp = OtelExporter(bus, ON, post=col, clock=lambda: now[0])
    exp.tick()
    start = exp.cursor()
    run_task(bus)
    col.down = True
    out = exp.tick()
    assert "error" in out and exp.cursor() == start and exp.status()["last_error"]
    assert exp.tick()["reason"] == "waiting to retry after an error"
    col.down = False
    now[0] += timedelta(seconds=6)
    assert exp.tick()["exported"] > 0 and exp.cursor() == bus.store.max_seq()
    assert exp.status()["last_error"] is None and exp.failures == 0


def test_cursor_survives_a_restart(bus):
    col = Collector()
    OtelExporter(bus, ON, post=col).tick()
    run_task(bus)
    OtelExporter(bus, ON, post=col).tick()
    assert bus.store.get_setting(CURSOR_KEY) == str(bus.store.max_seq())
    sent = len(col.spans())
    OtelExporter(bus, ON, post=col).tick()  # a fresh exporter on the same store resends nothing
    assert len(col.spans()) == sent


def test_off_by_default_and_config_from_env():
    assert not OtelConfig.from_env({}).enabled
    c = OtelConfig.from_env({"OTEL_EXPORTER_OTLP_ENDPOINT": "https://user:pw@cloud.langfuse.com/api/public/otel/",
                             "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Basic%20abc%3D, x-team = ops",
                             "OTEL_SERVICE_NAME": "my-agents",
                             "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "true"})
    assert c.enabled and c.endpoint == "https://user:pw@cloud.langfuse.com/api/public/otel/v1/traces"
    assert c.headers == {"Authorization": "Basic abc=", "x-team": "ops"} and c.service_name == "my-agents" and c.capture_content
    assert c.public_endpoint() == "https://cloud.langfuse.com/api/public/otel/v1/traces"  # no credentials shown
    traces = OtelConfig.from_env({"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://localhost:4318/v1/traces",
                                  "OTEL_EXPORTER_OTLP_ENDPOINT": "http://other:4318"})
    assert traces.endpoint == "http://localhost:4318/v1/traces"
    for bad in ({"OTEL_EXPORTER_OTLP_PROTOCOL": "grpc"}, {"OTEL_SDK_DISABLED": "true"}):
        c = OtelConfig.from_env({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318", **bad})
        assert not c.enabled and c.disabled_reason
    assert not OtelConfig.from_env({"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "file:///etc/passwd"}).enabled


def test_disabled_exporter_sends_nothing(bus):
    col = Collector()
    exp = OtelExporter(bus, OtelConfig(), post=col)
    run_task(bus)
    assert exp.tick()["exported"] == 0 and not col.posts and exp.cursor() is None
    with pytest.raises(ExportError):
        exp.export_thread(bus.store.list_threads()[0].id)


# ------------------------------------------------------------------ API (needs fastapi)

@pytest.fixture
def api():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    app = create_app(bus, observer_token=OBS, tick_seconds=0)
    return bus, app, TestClient(app)


def test_api_thread_otlp_status_and_backfill(api):
    bus, app, http = api
    tid, _, _ = run_task(bus)
    r = http.get(f"/v1/observe/threads/{tid}/otlp", headers=H)
    assert r.status_code == 200 and not check_genai(r.json())
    assert http.get(f"/v1/observe/threads/{tid}/otlp").status_code == 401
    assert http.get("/v1/observe/threads/thr_nope/otlp", headers=H).status_code == 404
    assert http.get("/v1/observe/otel", headers=H).json()["enabled"] is False
    assert http.post("/v1/observe/otel/export", json={"thread_id": tid}, headers=H).status_code == 409
    col = Collector()
    app.state.otel.config = ON
    app.state.otel.post = col
    r = http.post("/v1/observe/otel/export", json={"thread_id": tid}, headers=H)
    assert r.status_code == 200 and r.json()["trace_id"] == trace_id(tid) and r.json()["spans"] == len(col.spans())
    status = http.get("/v1/observe/otel", headers=H).json()
    assert status["endpoint"] == ON.endpoint and status["header_names"] == ["Authorization"] and "Basic abc" not in json.dumps(status)
    col.down = True
    assert http.post("/v1/observe/otel/export", json={"thread_id": tid}, headers=H).status_code == 502
