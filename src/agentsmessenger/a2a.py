"""A2A bridge, both directions.

Inbound: every registered agent is also reachable as an A2A agent.
    GET  /a2a/{agent}/.well-known/agent-card.json   (alias: agent.json)
    POST /a2a/{agent}                               JSON-RPC 2.0:
         message/send, tasks/get, tasks/cancel, and (a2a_inbound.py)
         message/stream, tasks/resubscribe, tasks/pushNotificationConfig/*
  An A2A task is a messenger thread (task id = thread id). The caller
  authenticates with its own messenger agent token (Bearer).

Outbound: A2AProxy registers a remote A2A agent as a messenger agent.
  Requests routed to it are forwarded with message/send, polled with
  tasks/get, and the outcome is posted back as a `result` (or `ask_human`
  when the remote needs input).

Outbound task streaming is supported for explicitly streaming-capable peers.
The inbound API is protocol 0.3 with SSE streaming and push notifications.
"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
import logging
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .a2a_inbound import INBOUND_METHODS, InboundA2A, mount_inbound, respond, wants_push
from .a2a_stream import STOP_STATES, Timeline, event_key, frames, kind_value, rpc_result, status_name
from .capability_cards import skill_to_a2a
from .bus import Bus, Forbidden, NotFound
from .client import MessengerError
from .guards import GuardError
from .models import Address, AgentRecord, Envelope, EnvelopeIn, Intent, Thread, ThreadState, TERMINAL

A2A_PROTOCOL_VERSION = "0.3.0"
log = logging.getLogger("agentsmessenger.a2a")

STATE_MAP = {
    ThreadState.open: "submitted",
    ThreadState.claimed: "submitted",
    ThreadState.working: "working",
    ThreadState.waiting_human: "input-required",
    ThreadState.verifying: "working",
    ThreadState.paused: "working",
    ThreadState.done: "completed",
    ThreadState.failed: "failed",
}
FINAL_A2A = {"completed", "failed", "canceled", "rejected"}

# JSON-RPC / A2A error codes
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
TASK_NOT_FOUND, TASK_NOT_CANCELABLE = -32001, -32002
SERVER_ERROR = -32000
# Guard refusals that A2A 0.3.0 (section 8.2) gives their own error code; every other one is a server error.
GUARD_RPC_CODES = {"not_cancelable": TASK_NOT_CANCELABLE}


# ----------------------------------------------------------------- mapping

def parts_to_content(parts: list[dict[str, Any]]) -> tuple[dict[str, Any], str | None, list[str]]:
    payload: dict[str, Any] = {}
    texts: list[str] = []
    artifacts: list[str] = []
    for p in parts or []:
        kind = p.get("kind") or p.get("type") or next((k for k in ("text", "data", "file") if k in p), None)
        if kind == "text":
            texts.append(str(p.get("text", "")))
        elif kind == "data" and isinstance(p.get("data"), dict):
            payload.update(p["data"])
        elif kind == "file":
            f = p.get("file") or {}
            if f.get("uri"):
                artifacts.append(f["uri"])
    return payload, ("\n".join(texts) or None), artifacts


def envelope_to_parts(e: Envelope) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if e.text:
        parts.append({"kind": "text", "text": e.text})
    if e.payload:
        parts.append({"kind": "data", "data": e.payload})
    for uri in e.artifacts:
        parts.append({"kind": "file", "file": {"uri": uri}})
    return parts or [{"kind": "text", "text": ""}]


def envelope_to_message(e: Envelope, t: Thread) -> dict[str, Any]:
    return {
        "kind": "message", "messageId": str(e.seq), "taskId": t.id, "contextId": t.id,
        "role": "user" if e.sender == t.creator else "agent",
        "parts": envelope_to_parts(e),
        "metadata": {"intent": e.intent.value, "sender": e.sender, "senderKind": e.sender_kind},
    }


def _review_verdict_ids(bus: Bus, t: Thread) -> set[str]:
    """Artifact ids of reviewers' verdicts: results that answer the router's review requests.
    A verdict judges the work; it isn't the task's output, so callers must not get it as an artifact."""
    review_reqs = {int(k) for k, m in (t.routing.get("messages") or {}).items() if m.get("kind") == "verification"}
    if not review_reqs:
        return set()
    return {f"seq-{m.seq}" for m in bus.store.thread_messages(t.id, 0, 10_000)
            if m.intent == Intent.result and m.in_reply_to in review_reqs}


def thread_to_task(bus: Bus, t: Thread, history: int = 20) -> dict[str, Any]:
    # The latest messages, newest first until there are enough; results come from the whole thread.
    msgs: list[Envelope] = []
    for m in bus.store.iter_thread_newest_first(t.id):
        if m.sender_kind != "system":
            msgs.append(m)
            if len(msgs) >= max(history, 1):
                break
    msgs.reverse()
    state = "canceled" if t.blackboard.get("a2a_canceled") else STATE_MAP[t.state]
    status: dict[str, Any] = {"state": state, "timestamp": t.updated_at.isoformat()}
    if state in ("input-required", "failed") and msgs:
        status["message"] = envelope_to_message(msgs[-1], t)
    artifacts = [
        {"artifactId": f"seq-{m.seq}", "name": "result", "parts": envelope_to_parts(m)}
        for m in bus.store.iter_thread(t.id) if m.sender_kind != "system" and m.intent == Intent.result
    ]
    verdicts = _review_verdict_ids(bus, t)
    artifacts = [a for a in artifacts if a["artifactId"] not in verdicts]
    return {
        "kind": "task", "id": t.id, "contextId": t.id, "status": status, "artifacts": artifacts,
        "history": [envelope_to_message(m, t) for m in msgs[-history:]] if history else [],
        "metadata": {"messenger": {"state": t.state.value, "owner": t.owner, "spentUsd": t.spent_usd}},
    }


def agent_card(a: AgentRecord, base_url: str) -> dict[str, Any]:
    cards = {s.id: s for s in a.skills}
    return {
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "name": a.name,
        "description": a.description or f"{a.name} on Agents Messenger",
        "url": f"{base_url.rstrip('/')}/a2a/{a.name}",
        "preferredTransport": "JSONRPC",
        "version": "0.1.0",
        "provider": {"organization": a.owner or "Agents Messenger", "url": base_url},
        "capabilities": {"streaming": True, "pushNotifications": True, "stateTransitionHistory": True},
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
        "security": [{"bearer": []}],
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [skill_to_a2a(cards.get(c), c, a.name) for c in a.capabilities]
        or [{"id": "general", "name": "general", "description": "Direct requests", "tags": []}],
    }


# ----------------------------------------------------------------- inbound

def inbound_a2a(bus: Bus, **kw: Any) -> InboundA2A:
    """Inbound streaming and push for this bus, using the task mapping above."""
    return InboundA2A(bus, to_task=thread_to_task, send=_message_send, **kw)


def mount_a2a(app: FastAPI, bus: Bus) -> None:
    inbound = app.state.a2a_inbound = inbound_a2a(bus)
    mount_inbound(app, inbound)

    def _card(request: Request, agent: str) -> dict[str, Any]:
        a = bus.store.get_agent(agent)
        if not a:
            raise HTTPException(404, "no such agent")
        return agent_card(a, str(request.base_url))

    @app.get("/a2a/{agent}/.well-known/agent-card.json", tags=["a2a"])
    def card(request: Request, agent: str) -> dict[str, Any]:
        return _card(request, agent)

    @app.get("/a2a/{agent}/.well-known/agent.json", tags=["a2a"], include_in_schema=False)
    def card_legacy(request: Request, agent: str) -> dict[str, Any]:
        return _card(request, agent)

    @app.post("/a2a/{agent}", tags=["a2a"])
    async def rpc(agent: str, request: Request, authorization: str | None = Header(None)) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            return _err(None, PARSE_ERROR, "parse error")
        rid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
            return _err(rid, INVALID_REQUEST, "invalid JSON-RPC request")
        tok = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
        try:
            caller = bus.authenticate(tok or "")
        except Forbidden:
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "unauthorized"}},
                                status_code=401)
        target = bus.store.get_agent(agent)
        if not target:
            return _err(rid, INVALID_PARAMS, f"no agent {agent!r}")
        params = body.get("params") or {}
        try:
            method = body["method"]
            if method in INBOUND_METHODS or (method == "message/send" and wants_push(params)):
                return await respond(inbound, rid, method, caller, target, params, request)
            if method == "message/send":
                result = await _message_send(bus, caller, target, params)
            elif method == "tasks/get":
                result = _tasks_get(bus, caller, params)
            elif method == "tasks/cancel":
                result = _tasks_cancel(bus, caller, params)
            else:
                return _err(rid, METHOD_NOT_FOUND, f"method {method!r} not supported")
        except NotFound as e:
            return _err(rid, TASK_NOT_FOUND, str(e))
        except Forbidden as e:
            return _err(rid, -32000, str(e))
        except GuardError as e:
            return _err(rid, guard_error_code(e), e.message, {"code": e.code})
        except (KeyError, TypeError, ValueError) as e:
            return _err(rid, INVALID_PARAMS, f"invalid params: {e}")
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _err(rid: Any, code: int, message: str, data: Any = None) -> JSONResponse:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": err})


def guard_error_code(e: GuardError) -> int:
    """The JSON-RPC error code for a guard refusal: -32002 for a task that can't be canceled."""
    return GUARD_RPC_CODES.get(e.code, SERVER_ERROR)


async def _message_send(bus: Bus, caller: AgentRecord, target: AgentRecord, params: dict[str, Any]) -> dict[str, Any]:
    msg, history = params["message"], requested_history(params.get("configuration"))  # checked before sending
    payload, text, artifacts = parts_to_content(msg.get("parts", []))
    cfg = params.get("configuration") or {}
    wait_s = blocking_wait_seconds(cfg)  # Checked before sending, so a refused wait sends nothing.
    task_id = msg.get("taskId")
    if task_id:
        t = bus.get_thread(task_id)
        bus.send(caller, EnvelopeIn(thread_id=t.id, intent=Intent.inform, payload=payload, text=text,
                                    artifacts=artifacts, idempotency_key=msg.get("messageId")), transport="a2a")
    else:
        capability = (msg.get("metadata") or {}).get("skill")
        env = EnvelopeIn(
            to=Address(agent=target.name), intent=Intent.request, payload=payload, text=text, artifacts=artifacts,
            subject=(text or capability or "A2A request")[:120], idempotency_key=msg.get("messageId"),
        )
        stored = bus.send(caller, env, transport="a2a")
        task_id = stored.thread_id
    if wait_s:
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            t = bus.get_thread(task_id)
            if t.state in TERMINAL or t.state == ThreadState.waiting_human:
                break
            await asyncio.sleep(0.2)
    return thread_to_task(bus, bus.get_thread(task_id), history)


# A blocking message/send holds its HTTP request open for at most this long, like GET /v1/inbox?wait=.
MAX_BLOCKING_WAIT_S = 30.0


def blocking_wait_seconds(cfg: dict[str, Any]) -> float:
    """How long a message/send with these configuration params waits for the task to settle: 0 when not blocking.

    timeoutSeconds defaults to and is capped at MAX_BLOCKING_WAIT_S. NaN, infinite, negative and
    non-numeric values raise ValueError, which the RPC answers as invalid params (-32602).
    """
    if not cfg.get("blocking"):
        return 0.0
    raw = cfg.get("timeoutSeconds", MAX_BLOCKING_WAIT_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError("configuration.timeoutSeconds must be a number of seconds")
    try:
        wait_s = float(raw)
    except (OverflowError, ValueError) as e:  # a huge int, or a string that isn't a number
        raise ValueError("configuration.timeoutSeconds must be a finite number of seconds") from e
    if not math.isfinite(wait_s) or wait_s < 0:
        raise ValueError("configuration.timeoutSeconds must be a finite number of seconds, 0 or more")
    return min(wait_s, MAX_BLOCKING_WAIT_S)


def _participant(bus: Bus, caller: AgentRecord, task_id: str) -> Thread:
    t = bus.get_thread(task_id)
    if caller.id not in t.participants:
        raise NotFound(f"no task {task_id!r}")
    return t


def _tasks_get(bus: Bus, caller: AgentRecord, params: dict[str, Any]) -> dict[str, Any]:
    t = _participant(bus, caller, params["id"])
    return thread_to_task(bus, t, requested_history(params))


def _tasks_cancel(bus: Bus, caller: AgentRecord, params: dict[str, Any]) -> dict[str, Any]:
    t = _participant(bus, caller, params["id"])
    if t.state in TERMINAL:
        raise GuardError("not_cancelable", "task already finished")
    if caller.id != t.creator:
        raise Forbidden("only the task's creator can cancel it")
    with bus.state_lock:  # tasks/get never sees the task failed but not yet marked canceled
        t = bus.set_state(caller, t.id, ThreadState.failed, "canceled via A2A")
        if t.state == ThreadState.failed:  # mark only work that really ended: set_state may refuse or reroute
            t.blackboard["a2a_canceled"] = True  # reserved key: agents can't set it through update_blackboard
            bus.store.save_thread(t)
    return thread_to_task(bus, bus.get_thread(t.id))


# How many history messages a task carries when the caller gives no historyLength.
DEFAULT_HISTORY_LENGTH = 20


def requested_history(holder: Any) -> int:
    """The historyLength asked for in `holder` (message/send's configuration, or tasks/get's params): 20 when absent.

    A2A types historyLength as an integer, so a whole number of 0 or more is taken, also written as 20.0 or "20".
    Infinite, NaN, fractional, negative, boolean and other values raise ValueError, which the RPC answers as
    invalid params (-32602) instead of a server error. message/send calls this before it sends anything.
    """
    if not holder:  # absent, null or empty, like `params.get("configuration") or {}`
        return DEFAULT_HISTORY_LENGTH
    if not isinstance(holder, dict):
        raise ValueError("configuration must be an object")
    raw = holder.get("historyLength")
    if raw is None:
        return DEFAULT_HISTORY_LENGTH
    count: int | None = None
    if isinstance(raw, int) and not isinstance(raw, bool):
        count = raw
    elif isinstance(raw, float) and raw.is_integer():  # False for inf and NaN, e.g. JSON 1e400
        count = int(raw)
    elif isinstance(raw, str) and raw.strip().isdecimal():
        count = int(raw)
    if count is None or count < 0:
        raise ValueError("historyLength must be a whole number of messages, 0 or more")
    return count


# ---------------------------------------------------------------- outbound

def card_speaks_jsonrpc_v1(card: dict[str, Any], url: str) -> bool:
    """True when the card lists a JSON-RPC 1.x interface at ``url`` (or at no URL).

    Peers publish their own cards, so a supportedInterfaces field that isn't a list, an entry that isn't an object,
    or a url that isn't a string is skipped rather than trusted or allowed to raise.
    """
    interfaces = card.get("supportedInterfaces")
    if not isinstance(interfaces, list):
        return False
    for interface in interfaces:
        if not isinstance(interface, dict):
            continue
        at = interface.get("url")
        if interface.get("protocolBinding") == "JSONRPC" and str(interface.get("protocolVersion", "")).startswith("1.") and \
                (not at or (isinstance(at, str) and at.rstrip("/") == url.rstrip("/"))):
            return True
    return False


class A2AClient:
    """Minimal A2A JSON-RPC client."""

    def __init__(self, url: str, token: str | None = None, http: httpx.Client | None = None) -> None:
        self.url = url
        self.streaming = False
        self.version = "0.3"
        self._http = http or httpx.Client(timeout=60)
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}

    def card(self) -> dict[str, Any]:
        origin = urlsplit(self.url)
        paths = dict.fromkeys(f"{base}/.well-known/{name}"
                             for base in (self.url.rstrip("/"), f"{origin.scheme}://{origin.netloc}")
                             for name in ("agent-card.json", "agent.json"))
        for path in paths:
            r = self._http.get(path, headers=self._headers)
            if r.status_code == 200:
                try:
                    card = r.json()
                except ValueError:  # a 200 that isn't JSON (e.g. a catch-all HTML page) is not a card
                    continue
                if not isinstance(card, dict):  # a list, string or number is not a card either
                    continue
                self.streaming = (card.get("capabilities") or {}).get("streaming") is True
                # The operator supplied the RPC URL. Do not follow card-advertised URLs or forward the token.
                if card_speaks_jsonrpc_v1(card, self.url):
                    self.version = "1.0"
                    self._headers["A2A-Version"] = self.version
                return card
        raise RuntimeError(f"no agent card at {self.url}")

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        rid = uuid.uuid4().hex
        r = self._http.post(self.url, headers=self._headers,
                            json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        r.raise_for_status()
        return rpc_result(r.json(), rid)

    def _stream(self, method: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        rid = uuid.uuid4().hex
        with self._http.stream("POST", self.url, headers={**self._headers, "Accept": "text/event-stream"},
                               json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) as r:
            r.raise_for_status()
            if r.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
                raise ValueError("A2A streaming endpoint did not return SSE")
            yield from frames(r.iter_lines(), rid)

    def _message(self, payload: dict[str, Any], text: str | None, task_id: str | None,
                 skill: str | None, message_id: str | None = None) -> dict[str, Any]:
        parts: list[dict[str, Any]] = []
        if text:
            parts.append({"text": text})
        if payload:
            parts.append({"data": payload})
        if not parts:
            parts = [{"text": ""}]
        if self.version == "0.3":
            parts = [{"kind": next(iter(p)), **p} for p in parts]
        msg: dict[str, Any] = {"role": "user" if self.version == "0.3" else "ROLE_USER",
                               "messageId": message_id or uuid.uuid4().hex, "parts": parts}
        if self.version == "0.3":
            msg["kind"] = "message"
        if task_id:
            msg["taskId"] = task_id
        if skill:
            msg["metadata"] = {"skill": skill}
        return msg

    def send(self, payload: dict[str, Any], text: str | None, task_id: str | None = None,
             blocking: bool = True, skill: str | None = None) -> dict[str, Any]:
        cfg = {"blocking": blocking} if self.version == "0.3" else {"returnImmediately": not blocking}
        result = self.call("message/send" if self.version == "0.3" else "SendMessage",
                           {"message": self._message(payload, text, task_id, skill), "configuration": cfg})
        return kind_value(result)[1]

    def send_stream(self, payload: dict[str, Any], text: str | None, *, skill: str | None = None,
                    message_id: str) -> Iterator[dict[str, Any]]:
        return self._stream("message/stream" if self.version == "0.3" else "SendStreamingMessage",
                            {"message": self._message(payload, text, None, skill, message_id)})

    def subscribe(self, task_id: str) -> Iterator[dict[str, Any]]:
        return self._stream("tasks/resubscribe" if self.version == "0.3" else "SubscribeToTask", {"id": task_id})

    def get(self, task_id: str) -> dict[str, Any]:
        result = self.call("tasks/get" if self.version == "0.3" else "GetTask", {"id": task_id})
        return kind_value(result)[1]


def task_outcome(task: dict[str, Any]) -> tuple[str, dict[str, Any], str | None]:
    """(a2a_state, payload, text) gathered from a task's artifacts or status message."""
    state = status_name(task["status"])
    payload: dict[str, Any] = {}
    texts: list[str] = []
    for art in task.get("artifacts") or []:
        p, t, _ = parts_to_content(art.get("parts", []))
        payload.update(p)
        if t:
            texts.append(t)
    if not texts and task["status"].get("message"):
        p, t, _ = parts_to_content(task["status"]["message"].get("parts", []))
        payload = payload or p
        if t:
            texts.append(t)
    return state, payload, ("\n".join(texts) or None)


class A2AProxy:
    """Runs a messenger agent that forwards its requests to a remote A2A agent."""

    def __init__(self, messenger: Any, remote: A2AClient, poll_seconds: float = 1.0, max_wait: float = 600) -> None:
        self.messenger = messenger  # agentsmessenger.Client authenticated as the proxy agent
        self.remote = remote
        self.poll_seconds = poll_seconds
        self.max_wait = max_wait

    def handle(self, delivery: dict[str, Any]) -> None:
        e = delivery["envelope"]
        route = delivery.get("route") or {}
        # The router's own copy of a request is work too when it is routed to this agent: a result sent back to be
        # fixed, or work passed on from another agent. Other system requests (reviews, calls for bids) are not.
        if e["intent"] != "request" or (e["sender_kind"] == "system" and route.get("kind") != "work"):
            return
        if route.get("revision"):  # the reviewer's feedback goes to the remote agent with the request
            e = {**e, "payload": {**(e.get("payload") or {}), "revision": route["revision"]}}
        tid = e["thread_id"]
        thread = self.messenger.thread(tid)
        own_id = self.messenger.me()["id"]
        if thread.get("owner") not in (None, own_id) or thread.get("state") in {"done", "failed", "paused", "verifying", "waiting_human"}:
            return
        if self.remote.streaming or thread.get("state") == "working":
            try:
                tags = self._previous_tags(tid, e["seq"], own_id)
            except (MessengerError, ValueError):
                return  # Do not dispatch without a readable attempt journal.
            if self.remote.streaming or tags:
                self._handle_stream(e, tags, thread)
                return
        try:
            self.messenger.claim(tid)
            self.messenger.set_state(tid, "working")
            task = self.remote.send(e.get("payload") or {}, e.get("text"), blocking=True,
                                    skill=(e.get("to") or {}).get("capability"))
            if "status" not in task and isinstance(task.get("parts"), list):
                self._post_message(e, task)  # a direct Message answer: final, with no task to poll
                return
            deadline = time.monotonic() + self.max_wait
            # Read the state as status_name does: an A2A 1.0 peer says TASK_STATE_COMPLETED, a 0.3 peer completed.
            while status_name(task["status"]) not in STOP_STATES and time.monotonic() < deadline:
                time.sleep(self.poll_seconds)
                task = self.remote.get(task["id"])
            state, payload, text = task_outcome(task)
            meta = {"a2a_task_id": task["id"], "a2a_state": state}
            if state == "completed":
                self.messenger.reply(e, "result", {**payload, "_a2a": meta}, text=text)
                self.messenger.set_state(tid, "done")
            elif state in ("input-required", "auth-required"):  # the remote waits for someone; the streaming path asks too
                self.messenger.reply(e, "ask_human", {**payload, "_a2a": meta},
                                     text=text or ("The remote agent needs more input." if state == "input-required"
                                                   else "The remote agent needs you to sign in or grant access."))
            else:
                self.messenger.reply(e, "error", {**payload, "_a2a": meta}, text=text or f"remote task {state}")
                self.messenger.set_state(tid, "failed", f"remote task {state}")
        except Exception as ex:  # pylint: disable=broad-exception-caught  # report, don't crash the proxy
            try:
                self.messenger.reply(e, "error", {"error": str(ex)}, text=f"A2A proxy error: {ex}")
                self.messenger.set_state(tid, "failed", "proxy error")
            except Exception:  # pylint: disable=broad-exception-caught  # best effort while already failing
                pass

    def _post_message(self, request: dict[str, Any], message: dict[str, Any]) -> None:
        """Post a peer's direct Message reply to message/send as the result and finish the thread."""
        payload, text, _ = parts_to_content(message["parts"])
        meta = {"a2a_message_id": message.get("messageId"), "a2a_state": "completed"}
        self.messenger.reply(request, "result", {**payload, "_a2a": meta}, text=text)
        self.messenger.set_state(request["thread_id"], "done")

    def _handle_stream(self, request: dict[str, Any], tags: list[dict[str, Any]], thread: dict[str, Any]) -> None:
        tid, seq = request["thread_id"], request["seq"]
        if any(t.get("kind") == "dispatch_unconfirmed" for t in tags):
            return  # The human has the handoff; redelivery is not authorization to resend.
        finished = next((t for t in tags if t.get("kind") == "bridge_finished"), None)
        if finished:
            if thread.get("state") == "working":
                state = finished["a2a_state"]
                if state not in {"input-required", "auth-required"}:
                    self.messenger.set_state(tid, "done" if state == "completed" else "failed")
            return
        task_id = next((t.get("task_id") for t in tags if t.get("kind") == "task_started"), None)
        attempted = any(t.get("kind") == "dispatching" for t in tags)
        timeline = Timeline(self.messenger, request, task_id)
        try:
            self.messenger.claim(tid)
            if thread.get("state") != "working":
                self.messenger.set_state(tid, "working")
            if not task_id and not attempted:
                nonce = uuid.uuid4().hex
                marker = self.messenger.reply(request, "inform", {"_a2a": {"kind": "dispatching", "nonce": nonce}},
                                              idempotency_key=event_key(seq, "pending", "dispatching", ""))
                if marker["payload"]["_a2a"].get("nonce") != nonce:
                    return  # Another handler won the durable dispatch reservation.
                attempted = True
                initial = self.remote.send_stream(request.get("payload") or {}, request.get("text"),
                                                  skill=(request.get("to") or {}).get("capability"),
                                                  message_id=event_key(seq, "pending", "dispatch", ""))
                try:
                    direct = self._consume_stream(initial, timeline)
                except (httpx.TransportError, ValueError, RuntimeError):
                    if not timeline.task_id:
                        raise
                    direct = None
                if direct is not None:
                    self._post_direct_message(request, direct)
                    return
            elif not task_id:
                raise RuntimeError("remote dispatch outcome is unknown; will not repeat it")
            self._reconcile_stream(timeline)
            state, payload, body = task_outcome(timeline.snapshot())
            if not timeline.task_id:
                raise RuntimeError("A2A stream returned no task")
            result_tag = {"kind": "bridge_finished", "a2a_task_id": timeline.task_id, "a2a_state": state, "evidence": "lookup-confirmed"}
            intent = "result" if state == "completed" else "ask_human" if state in {"input-required", "auth-required"} else "error"
            self.messenger.reply(request, intent, {**payload, "_a2a": result_tag},
                                 text=body or (None if intent == "result" else f"Remote A2A task: {state}"),
                                 idempotency_key=event_key(seq, timeline.task_id, "bridge_finished", state))
            if intent == "result":
                self.messenger.set_state(tid, "done")
            elif intent == "error":
                self.messenger.set_state(tid, "failed", f"remote task {state}")
        except MessengerError:
            return  # A thread may have been paused or reassigned; don't force a local state change.
        except (httpx.HTTPError, ValueError, RuntimeError, KeyError, TypeError) as ex:
            # Do not publish arbitrary server text or re-dispatch a possibly accepted request.
            self._report_interruption(request, timeline.task_id, attempted, type(ex).__name__)

    def _report_interruption(self, request: dict[str, Any], task_id: str | None, attempted: bool, error: str) -> None:
        seq = request["seq"]
        try:
            if attempted and not task_id:
                self.messenger.reply(request, "ask_human", {"_a2a": {"kind": "dispatch_unconfirmed"}},
                                     text="Remote A2A dispatch is unconfirmed and returned no task ID. "
                                          "Check the remote before deciding whether to submit a new request. "
                                          "This request will not be sent again automatically.",
                                     idempotency_key=event_key(seq, "pending", "dispatch_unconfirmed", ""))
            else:
                self.messenger.reply(request, "inform", {"_a2a": {"kind": "bridge_interrupted", "task_id": task_id}},
                                     text=f"A2A bridge interrupted ({error}); remote outcome is not confirmed.",
                                     idempotency_key=event_key(seq, task_id or "pending", "interrupted", ""))
        except MessengerError:
            pass

    def _previous_tags(self, thread_id: str, seq: int, own_id: str) -> list[dict[str, Any]]:
        tags = []
        after = seq
        while page := self.messenger.messages(thread_id, after):
            for delivery in page:
                msg = delivery["envelope"]
                data = msg.get("payload", {}).get("_a2a")
                if msg.get("sender") == own_id and msg.get("in_reply_to") == seq and isinstance(data, dict):
                    tags.append(data)
            cursor = page[-1]["envelope"]["seq"]
            if cursor <= after:
                raise ValueError("Messenger returned a non-advancing cursor")
            after = cursor
        return tags

    @staticmethod
    def _consume_stream(updates: Iterator[dict[str, Any]], timeline: Timeline) -> dict[str, Any] | None:
        """Feed stream events into the timeline. Returns a direct Message answer, which ends the stream."""
        try:
            for update in updates:
                kind, event = kind_value(update)
                if kind == "message" and not timeline.task_id:
                    # A peer may answer message/stream with one Message and no task: that is its final reply.
                    return event
                timeline.ingest(update)
                if status_name(timeline.status) in STOP_STATES:
                    break
        finally:
            close = getattr(updates, "close", None)
            if close:
                close()
        return None

    def _post_direct_message(self, request: dict[str, Any], message: dict[str, Any]) -> None:
        """Post a streamed direct Message reply as the result and finish the thread; there is no task to reconcile."""
        parts = message.get("parts")
        if not isinstance(parts, list):
            raise ValueError("A2A message has no parts")
        payload, text, _ = parts_to_content(parts)
        # bridge_finished lets a redelivery after a crash settle the thread instead of reporting an unknown dispatch.
        tag = {"kind": "bridge_finished", "a2a_task_id": None, "a2a_message_id": message.get("messageId"),
               "a2a_state": "completed", "evidence": "direct-message"}
        self.messenger.reply(request, "result", {**payload, "_a2a": tag}, text=text,
                             idempotency_key=event_key(request["seq"], "pending", "bridge_finished", "completed"))
        self.messenger.set_state(request["thread_id"], "done")

    def _reconcile_stream(self, timeline: Timeline) -> None:
        # Check a snapshot before resubscribing, including when the remote finished offline.
        # If a task finishes in the snapshot/subscription race, the next GetTask settles it.
        deadline = time.monotonic() + self.max_wait
        while timeline.task_id and time.monotonic() < deadline:
            timeline.ingest(self.remote.get(timeline.task_id), confirmed=True)
            if status_name(timeline.status) in STOP_STATES:
                return
            try:
                self._consume_stream(self.remote.subscribe(timeline.task_id), timeline)
            except (httpx.TransportError, ValueError, RuntimeError):
                pass
            if status_name(timeline.status) in STOP_STATES:
                # The stream can be ahead of the task store. Only lookup settles it.
                timeline.ingest(self.remote.get(timeline.task_id), confirmed=True)
                if status_name(timeline.status) in STOP_STATES:
                    return
            time.sleep(self.poll_seconds)
        raise RuntimeError("A2A task did not finish within the reconciliation window")

    def run(self, stop: Any = None) -> None:
        self.messenger.listen(self._serve, stop=stop or (lambda: False))

    def _serve(self, delivery: dict[str, Any]) -> None:
        """handle() for the listen loop: a messenger error on one delivery is logged, not raised.

        listen() stops at the first exception a handler raises, so one failed thread read or a
        server restart mid-request would end the proxy for every thread. Other errors still raise."""
        try:
            self.handle(delivery)
        except (MessengerError, httpx.HTTPError) as ex:
            e = delivery.get("envelope") or {}
            log.warning("A2A proxy skipped message %s on thread %s: %s: %s", e.get("seq"), e.get("thread_id"),
                        type(ex).__name__, ex)
