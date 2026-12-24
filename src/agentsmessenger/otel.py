"""OpenTelemetry spans per envelope, sent as OTLP/JSON over plain HTTP.

Every thread becomes one trace and every envelope one span, so an owner can open a task in any
OpenTelemetry backend (agent-tracer, Langfuse, Jaeger, Grafana Tempo, ...) and see who did what,
how long each agent took to answer and what it cost. Agent turns follow the GenAI semantic
conventions (`invoke_agent {agent}`, `gen_ai.agent.name`, `gen_ai.conversation.id`); messenger
details go under `amsg.*`.

No OpenTelemetry SDK is needed: the spans are built here and posted with the standard library.
Export is off unless an OTLP endpoint is set with the standard variables:

    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT  full URL, e.g. http://localhost:4318/v1/traces
    OTEL_EXPORTER_OTLP_ENDPOINT         base URL; /v1/traces is added
    OTEL_EXPORTER_OTLP_HEADERS          k=v,k2=v2 (e.g. an Authorization header for Langfuse)
    OTEL_SERVICE_NAME                   defaults to agentsmessenger
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true   also send subjects, text and payloads

IDs are derived from the thread id and the envelope's sequence number, so exporting the same
thread twice gives the same trace and span IDs.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import __version__
from .bus import Bus
from .models import TERMINAL, AgentRecord, Envelope, Intent, Thread, ThreadState, utcnow

log = logging.getLogger("agentsmessenger.otel")

CURSOR_KEY = "otel.cursor"  # seq of the last envelope sent to the backend
SCOPE = "agentsmessenger.otel"
MAX_CONTENT = 4096  # characters of text or payload kept per attribute when content capture is on
SPAN_KIND_INTERNAL = 1
STATUS_UNSET, STATUS_OK, STATUS_ERROR = 0, 1, 2
# gen_ai.operation.name values defined by the GenAI semantic conventions.
GENAI_OPERATIONS = {"chat", "create_agent", "embeddings", "execute_tool", "generate_content", "invoke_agent",
                    "text_completion"}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TRUE = {"1", "true", "yes", "on"}

PostFn = Callable[[str, bytes, Mapping[str, str], float], int]


class ExportError(Exception):
    """The OTLP endpoint could not be reached or refused the spans."""


# ------------------------------------------------------------------ config

def _parse_headers(raw: str) -> dict[str, str]:
    """OTEL_EXPORTER_OTLP_HEADERS: comma-separated key=value pairs, values URL-encoded."""
    out: dict[str, str] = {}
    for part in raw.split(","):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            out[key.strip()] = urllib.parse.unquote(value.strip())
    return out


def _endpoint_problem(endpoint: str) -> str | None:
    """Why an OTLP endpoint can't be used, or None. Never raises: a bad URL turns export off with a reason
    instead of stopping the server at start-up or breaking the status endpoint later."""
    try:
        parts = urllib.parse.urlsplit(endpoint)
        _ = parts.port  # an out-of-range or non-numeric port raises ValueError here
    except ValueError:  # the message can quote the netloc, credentials included, so it isn't passed on
        return "the OTLP endpoint is not a valid URL (check its host and port)"
    if parts.scheme not in ("http", "https"):
        return "the OTLP endpoint must be an http or https URL"
    if not parts.hostname:
        return "the OTLP endpoint has no host"
    return None


@dataclass(frozen=True)
class OtelConfig:
    endpoint: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    service_name: str = "agentsmessenger"
    capture_content: bool = False
    timeout_s: float = 5.0
    batch: int = 200
    disabled_reason: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint) and self.disabled_reason is None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "OtelConfig":
        env = os.environ if environ is None else environ
        endpoint = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
        if not endpoint and env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
            endpoint = env["OTEL_EXPORTER_OTLP_ENDPOINT"].strip().rstrip("/") + "/v1/traces"
        headers = _parse_headers(env.get("OTEL_EXPORTER_OTLP_HEADERS", ""))
        headers.update(_parse_headers(env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "")))
        protocol = (env.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL") or env.get("OTEL_EXPORTER_OTLP_PROTOCOL") or "http/json").strip()
        reason = None
        if env.get("OTEL_SDK_DISABLED", "").strip().lower() == "true":
            reason = "OTEL_SDK_DISABLED is true"
        elif endpoint and (problem := _endpoint_problem(endpoint)):
            reason = problem
        elif protocol != "http/json":
            reason = f"only the http/json OTLP protocol is supported (got {protocol})"
        capture = env.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "").strip().lower() in _TRUE
        return cls(endpoint=endpoint or None, headers=headers, capture_content=capture, disabled_reason=reason,
                   service_name=env.get("OTEL_SERVICE_NAME", "").strip() or "agentsmessenger")

    def public_endpoint(self) -> str | None:
        """The endpoint without credentials, query or fragment, safe to show. Host and port are kept as
        written, so an IPv6 host keeps its brackets; None when the endpoint can't be parsed at all."""
        if not self.endpoint:
            return None
        try:
            parts = urllib.parse.urlsplit(self.endpoint)
        except ValueError:
            return None
        host_port = parts.netloc.rpartition("@")[2]  # drop user:password@, as urlsplit's own hostname does
        return f"{parts.scheme}://{host_port}{parts.path}"


def post_json(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> int:
    """POST an OTLP/JSON body with the standard library. Raises ExportError on any failure."""
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # the operator sets the URL, not agents
            return int(resp.status)
    except urllib.error.HTTPError as e:
        raise ExportError(f"the OTLP endpoint answered HTTP {e.code}") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ExportError(f"could not reach the OTLP endpoint: {e}") from e
    except http.client.InvalidURL as e:  # e.g. a non-numeric port; its message can quote the host, so it isn't passed on
        raise ExportError("the OTLP endpoint is not a valid URL (check its host and port)") from e
    except http.client.HTTPException as e:  # not an OSError: a bad status line or headers from something that isn't HTTP
        raise ExportError(f"the OTLP endpoint did not answer with valid HTTP ({type(e).__name__})") from e


# ------------------------------------------------------------------ IDs, times, attributes

def trace_id(thread_id: str) -> str:
    return hashlib.sha256(f"amsg-trace:{thread_id}".encode()).hexdigest()[:32]


def span_id(thread_id: str, seq: int | None = None) -> str:
    """The thread's root span when seq is None, else the span of envelope seq."""
    return hashlib.sha256(f"amsg-span:{thread_id}:{'root' if seq is None else seq}".encode()).hexdigest()[:16]


def unix_nanos(dt: datetime) -> str:
    """Exact nanoseconds since the epoch, as OTLP/JSON's decimal string (naive times are taken as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    d = dt - _EPOCH
    return str((d.days * 86400 + d.seconds) * 10**9 + d.microseconds * 1000)


def _value(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_value(x) for x in v]}}
    return {"stringValue": str(v)}


def attributes(values: Mapping[str, Any]) -> list[dict[str, Any]]:
    """OTLP key/value list; None values are left out."""
    return [{"key": k, "value": _value(v)} for k, v in values.items() if v is not None]


def _clip(s: str) -> str:
    return s if len(s) <= MAX_CONTENT else s[:MAX_CONTENT] + "…"


# ------------------------------------------------------------------ spans

class SpanBuilder:
    """Turns stored threads and envelopes into OTLP spans. Reads only; never writes to the store."""

    def __init__(self, bus: Bus, config: OtelConfig) -> None:
        self.bus = bus
        self.config = config
        self._agents: dict[str, AgentRecord | None] = {}
        self._envs: dict[int, Envelope | None] = {}

    def agent(self, ref: str | None) -> AgentRecord | None:
        if not ref:
            return None
        if ref not in self._agents:
            self._agents[ref] = self.bus.store.get_agent(ref)
        return self._agents[ref]

    def name_of(self, ref: str | None) -> str | None:
        a = self.agent(ref)
        return a.name if a else ref

    def envelope(self, seq: int) -> Envelope | None:
        if seq not in self._envs:
            self._envs[seq] = self.bus.store.get_message(seq)
        return self._envs[seq]

    def root_span(self, t: Thread, now: datetime | None = None, content: bool | None = None) -> dict[str, Any]:
        """The thread itself: from when it was opened to when it closed (or now, while still open)."""
        content = self.config.capture_content if content is None else content
        is_open = t.state not in TERMINAL
        end = (now or utcnow()) if is_open else t.updated_at
        label = t.kind or t.capability or "task"
        status: dict[str, Any] = {"code": STATUS_UNSET}
        if t.state == ThreadState.done:
            status = {"code": STATUS_OK}
        elif t.state == ThreadState.failed:
            status = {"code": STATUS_ERROR, "message": "thread failed"}
        attrs = {
            "gen_ai.conversation.id": t.id,
            "session.id": t.id,  # groups the trace into a session in backends such as Langfuse
            "amsg.thread.id": t.id,
            "amsg.thread.state": t.state.value,
            "amsg.thread.open": is_open,
            "amsg.thread.kind": t.kind,
            "amsg.thread.capability": t.capability,
            "amsg.thread.owner": self.name_of(t.owner),
            "amsg.thread.creator": self.name_of(t.creator),
            "amsg.thread.participants": [self.name_of(p) or p for p in t.participants] or None,
            "amsg.thread.message_count": t.message_count,
            "amsg.thread.spent_usd": float(t.spent_usd),
            "amsg.thread.budget_usd": None if t.budget_usd is None else float(t.budget_usd),
            "amsg.thread.verification": (t.verification or {}).get("status"),
            "amsg.thread.subject": _clip(t.subject) if content else None,
        }
        return {"traceId": trace_id(t.id), "spanId": span_id(t.id), "parentSpanId": "",
                "name": f"amsg.thread {label}", "kind": SPAN_KIND_INTERNAL,
                "startTimeUnixNano": unix_nanos(t.created_at), "endTimeUnixNano": unix_nanos(max(end, t.created_at)),
                "attributes": attributes(attrs), "status": status}

    def envelope_span(self, env: Envelope, content: bool | None = None) -> dict[str, Any]:
        """One envelope. An agent's reply spans from the envelope it answers to its own; anything else is a point in time."""
        content = self.config.capture_content if content is None else content
        parent, start = span_id(env.thread_id), env.created_at
        replied = self.envelope(env.in_reply_to) if env.in_reply_to else None
        if replied is not None and replied.thread_id == env.thread_id and replied.seq < env.seq:
            parent = span_id(env.thread_id, replied.seq)
            start = min(replied.created_at, env.created_at)
        attrs: dict[str, Any] = {"gen_ai.conversation.id": env.thread_id}
        event = env.payload.get("event") if env.sender_kind == "system" else None
        if env.sender_kind == "agent":
            a = self.agent(env.sender)
            name = a.name if a else env.sender
            provider = (a.vendor.strip().lower() if a and a.vendor else "") or "unknown"
            attrs.update({"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": name, "gen_ai.agent.id": env.sender,
                          "gen_ai.provider.name": provider, "gen_ai.system": provider})
            span_name = f"invoke_agent {name}"
        else:
            span_name = f"{env.sender_kind} {event if isinstance(event, str) and event else env.intent.value}"
        status: dict[str, Any] = {"code": STATUS_UNSET}
        if env.intent == Intent.error:
            code = env.payload.get("code")
            attrs["error.type"] = code if isinstance(code, str) and 0 < len(code) <= 64 else "_OTHER"
            status = {"code": STATUS_ERROR, "message": "the sender reported an error"}
        attrs.update({
            "amsg.envelope.seq": env.seq,
            "amsg.envelope.intent": env.intent.value,
            "amsg.envelope.sender_kind": env.sender_kind,
            "amsg.envelope.event": event if isinstance(event, str) else None,
            "amsg.envelope.to.agent": self.name_of(env.to.agent),
            "amsg.envelope.to.capability": env.to.capability,
            "amsg.envelope.in_reply_to": env.in_reply_to,
            "amsg.envelope.on_behalf_of": env.on_behalf_of,
            "amsg.envelope.cost_usd": float(env.cost_usd) if env.cost_usd else None,
            "amsg.envelope.tokens_used": env.tokens_used,
            "amsg.envelope.signed": env.signature is not None,
            "amsg.envelope.verified": env.verified,
        })
        if content:
            attrs["amsg.envelope.text"] = _clip(env.text) if env.text else None
            attrs["amsg.envelope.payload"] = _clip(json.dumps(env.payload, default=str)) if env.payload else None
        return {"traceId": trace_id(env.thread_id), "spanId": span_id(env.thread_id, env.seq), "parentSpanId": parent,
                "name": span_name, "kind": SPAN_KIND_INTERNAL,
                "startTimeUnixNano": unix_nanos(start), "endTimeUnixNano": unix_nanos(env.created_at),
                "attributes": attributes(attrs), "status": status}

    def request(self, spans: list[dict[str, Any]]) -> dict[str, Any]:
        """An OTLP ExportTraceServiceRequest holding these spans."""
        resource = attributes({"service.name": self.config.service_name, "service.version": __version__})
        return {"resourceSpans": [{"resource": {"attributes": resource},
                                   "scopeSpans": [{"scope": {"name": SCOPE, "version": __version__}, "spans": spans}]}]}


# ------------------------------------------------------------------ checks

def check_genai(doc: Mapping[str, Any]) -> list[str]:
    """Problems with an OTLP/JSON trace request, checked against OTLP and the GenAI agent-span conventions.
    An empty list means it passes."""
    problems: list[str] = []

    def hexid(v: Any, n: int) -> bool:
        return isinstance(v, str) and len(v) == n and all(c in "0123456789abcdef" for c in v) and set(v) != {"0"}

    for rs in doc.get("resourceSpans") or []:
        keys = {a["key"] for a in (rs.get("resource") or {}).get("attributes", [])}
        if "service.name" not in keys:
            problems.append("resource: service.name missing")
        for ss in rs.get("scopeSpans") or []:
            for s in ss.get("spans") or []:
                where = f"span {s.get('name')!r}"
                if not hexid(s.get("traceId"), 32):
                    problems.append(f"{where}: traceId must be 32 lowercase hex characters, not all zero")
                if not hexid(s.get("spanId"), 16):
                    problems.append(f"{where}: spanId must be 16 lowercase hex characters, not all zero")
                if s.get("parentSpanId") and not hexid(s["parentSpanId"], 16):
                    problems.append(f"{where}: parentSpanId must be empty or 16 hex characters")
                if not s.get("name"):
                    problems.append("span with no name")
                if s.get("kind") not in range(6):
                    problems.append(f"{where}: kind must be 0 to 5")
                start, end = str(s.get("startTimeUnixNano", "")), str(s.get("endTimeUnixNano", ""))
                if not (start.isdigit() and end.isdigit()) or int(end) < int(start):
                    problems.append(f"{where}: start and end must be nanosecond strings with end >= start")
                attrs = {a["key"]: a["value"] for a in s.get("attributes", [])}
                if len(attrs) != len(s.get("attributes", [])):
                    problems.append(f"{where}: attribute keys repeat")
                problems.extend(_check_genai_span(where, s, attrs))
    return problems


def _check_genai_span(where: str, span: Mapping[str, Any], attrs: Mapping[str, Any]) -> list[str]:
    op = attrs.get("gen_ai.operation.name", {}).get("stringValue")
    if op is None:
        return []
    out = []
    if op not in GENAI_OPERATIONS:
        out.append(f"{where}: gen_ai.operation.name {op!r} is not a GenAI operation")
    if "gen_ai.provider.name" not in attrs:
        out.append(f"{where}: gen_ai.provider.name is required on GenAI spans")
    agent = attrs.get("gen_ai.agent.name", {}).get("stringValue")
    if op == "invoke_agent" and span.get("name") != (f"invoke_agent {agent}" if agent else "invoke_agent"):
        out.append(f"{where}: an invoke_agent span is named 'invoke_agent {{gen_ai.agent.name}}'")
    if (span.get("status") or {}).get("code") == STATUS_ERROR and "error.type" not in attrs:
        out.append(f"{where}: error.type is required when the operation failed")
    return out


# ------------------------------------------------------------------ exporter

class OtelExporter:
    """Sends a span for each new envelope, and the thread's root span when it closes.

    The server's ticker calls safe_tick(); the cursor lives in the settings table, so a restart
    picks up where it left off. On first start the cursor begins at the newest envelope: history
    is not sent unless asked for (POST /v1/observe/otel/export)."""

    def __init__(self, bus: Bus, config: OtelConfig | None = None, post: PostFn | None = None,
                 clock: Callable[[], datetime] = utcnow) -> None:
        self.bus = bus
        self.config = config or OtelConfig.from_env()
        self.post = post or post_json
        self.clock = clock
        self.exported = 0
        self.failures = 0
        self.last_error: str | None = None
        self.last_export: datetime | None = None
        self.retry_at: datetime | None = None

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def builder(self) -> SpanBuilder:
        return SpanBuilder(self.bus, self.config)

    def cursor(self) -> int | None:
        raw = self.bus.store.get_setting(CURSOR_KEY)
        return int(raw) if raw and raw.isdigit() else None

    # ------------------------------------------------------------ whole threads
    def thread_messages(self, thread_id: str) -> list[Envelope]:
        out: list[Envelope] = []
        after = 0
        while True:
            page = self.bus.store.thread_messages(thread_id, after, 500)
            out.extend(page)
            if len(page) < 500:
                return out
            after = page[-1].seq

    def thread_request(self, thread_id: str, content: bool | None = None) -> dict[str, Any]:
        """The whole thread as one OTLP request: its root span and a span per envelope."""
        t = self.bus.store.get_thread(thread_id)
        if t is None:
            raise KeyError(thread_id)
        b = self.builder()
        spans = [b.root_span(t, self.clock(), content)] + [b.envelope_span(e, content) for e in self.thread_messages(thread_id)]
        return b.request(spans)

    def export_thread(self, thread_id: str) -> dict[str, Any]:
        """Send one whole thread now (a backfill). Raises KeyError, or ExportError when the endpoint fails."""
        doc = self.thread_request(thread_id)
        n = len(doc["resourceSpans"][0]["scopeSpans"][0]["spans"])
        self._send(doc, n)
        return {"thread_id": thread_id, "trace_id": trace_id(thread_id), "spans": n}

    # ------------------------------------------------------------ live export
    def batch_spans(self, envs: Iterable[Envelope]) -> list[dict[str, Any]]:
        """Spans for these envelopes, plus the root span of each thread that has closed and whose last envelope is here."""
        b = self.builder()
        envs = list(envs)
        spans = [b.envelope_span(e) for e in envs]
        seqs = {e.seq for e in envs}
        for thread_id in dict.fromkeys(e.thread_id for e in envs):
            t = self.bus.store.get_thread(thread_id)
            last = self.bus.store.last_messages(thread_id, 1) if t and t.state in TERMINAL else []
            if t and last and last[-1].seq in seqs:
                spans.append(b.root_span(t))
        return spans

    def tick(self) -> dict[str, Any]:
        """Send what's new since the cursor. Returns what happened; never raises for endpoint failures."""
        if not self.enabled:
            return {"exported": 0, "reason": self.config.disabled_reason or "no OTLP endpoint set"}
        now = self.clock()
        if self.retry_at and now < self.retry_at:
            return {"exported": 0, "reason": "waiting to retry after an error"}
        cursor = self.cursor()
        if cursor is None:  # first start: begin at the newest envelope, don't replay history
            self.bus.store.set_setting(CURSOR_KEY, str(self.bus.store.max_seq()))
            return {"exported": 0, "reason": "started"}
        envs = list(self.bus.store.messages_since(cursor, self.config.batch))
        if not envs:
            return {"exported": 0, "reason": "nothing new"}
        spans = self.batch_spans(envs)
        try:
            self._send(self.builder().request(spans), len(spans))
        except ExportError as e:
            self.failures += 1
            self.retry_at = now + timedelta(seconds=min(300, 5 * 2 ** (self.failures - 1)))
            log.warning("OpenTelemetry export failed (%s); retrying after %s", e, self.retry_at.isoformat())
            return {"exported": 0, "error": str(e)}
        self.bus.store.set_setting(CURSOR_KEY, str(envs[-1].seq))
        return {"exported": len(spans), "cursor": envs[-1].seq}

    def safe_tick(self) -> None:
        try:
            self.tick()
        except Exception:  # pylint: disable=broad-exception-caught  # never stop the server's ticker over tracing
            log.exception("OpenTelemetry export tick failed")

    def _send(self, doc: dict[str, Any], n: int) -> None:
        if not self.enabled:
            raise ExportError(self.config.disabled_reason or "no OTLP endpoint set")
        body = json.dumps(doc, separators=(",", ":")).encode()
        try:
            self.post(self.config.endpoint or "", body, self.config.headers, self.config.timeout_s)
        except ExportError as e:
            self.last_error = str(e)
            raise
        self.exported += n
        self.failures = 0
        self.retry_at = None
        self.last_error = None
        self.last_export = self.clock()

    def status(self) -> dict[str, Any]:
        c = self.config
        return {"enabled": c.enabled, "endpoint": c.public_endpoint(), "disabled_reason": c.disabled_reason,
                "header_names": sorted(c.headers), "service_name": c.service_name, "capture_content": c.capture_content,
                "cursor": self.cursor(), "spans_exported": self.exported, "last_export": self.last_export,
                "last_error": self.last_error, "retry_at": self.retry_at}


# ------------------------------------------------------------------ API

class ExportBody(BaseModel):
    thread_id: str = Field(min_length=1, max_length=64)


def mount_otel(app: FastAPI, bus: Bus, observer_auth: Callable[..., None], config: OtelConfig | None = None,
               post: PostFn | None = None) -> OtelExporter:
    """Observer API for OpenTelemetry. The server's ticker calls the returned exporter's safe_tick() when it's enabled."""
    exporter = OtelExporter(bus, config, post)
    auth = [Depends(observer_auth)]

    @app.get("/v1/observe/otel", dependencies=auth)
    def otel_status() -> dict[str, Any]:
        """Whether threads are sent to an OpenTelemetry backend, where, and how it's going."""
        return exporter.status()

    @app.get("/v1/observe/threads/{thread_id}/otlp", dependencies=auth)
    def thread_otlp(thread_id: str, content: bool = False) -> dict[str, Any]:
        """The thread as OTLP/JSON spans: post it to any collector's /v1/traces, or open it in agent-tracer."""
        try:
            return exporter.thread_request(thread_id, content)
        except KeyError as e:
            raise HTTPException(404, "no such thread") from e

    @app.post("/v1/observe/otel/export", dependencies=auth)
    def otel_export(body: ExportBody) -> dict[str, Any]:
        """Send one whole thread to the configured backend now, e.g. one that finished before export was turned on."""
        if not exporter.enabled:
            raise HTTPException(409, f"OpenTelemetry export is off: {exporter.config.disabled_reason or 'no OTLP endpoint set'}")
        try:
            return exporter.export_thread(body.thread_id)
        except KeyError as e:
            raise HTTPException(404, "no such thread") from e
        except ExportError as e:
            raise HTTPException(502, str(e)) from e

    return exporter
