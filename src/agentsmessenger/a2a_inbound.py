"""Inbound A2A streaming and push notifications (A2A protocol 0.3.0).

Outside A2A clients that send work into the messenger can follow it two ways:

- `message/stream` and `tasks/resubscribe` answer with Server-Sent Events. Each
  `data:` line is a JSON-RPC response whose result is a Task snapshot, a
  TaskStatusUpdateEvent or a TaskArtifactUpdateEvent. Every event has an SSE id,
  so a client that reconnects with `Last-Event-ID` gets the events it missed.
- `tasks/pushNotificationConfig/{set,get,list,delete}` register webhooks. Each
  status change is POSTed there as the Task, with the client's token in
  `X-A2A-Notification-Token` and a server-signed JWT (EdDSA, key in the JWKS),
  retried with backoff. Webhook URLs on private, loopback or link-local
  addresses are refused unless the operator allows private webhooks.

Events come from diffing the thread's A2A view, so every path that changes a
thread (agents, the router, the human) shows up without new hooks in the bus.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import os
import random
import socket
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .a2a_stream import STOP_STATES
from .bus import Bus, NotFound
from .models import AgentRecord, Thread, TERMINAL
from .signing import verify_bytes

STREAM_METHODS = ("message/stream", "tasks/resubscribe")
PUSH_METHODS = ("tasks/pushNotificationConfig/set", "tasks/pushNotificationConfig/get",
                "tasks/pushNotificationConfig/list", "tasks/pushNotificationConfig/delete")
INBOUND_METHODS = frozenset(STREAM_METHODS + PUSH_METHODS)
TERMINAL_A2A = {"completed", "failed", "canceled", "rejected"}  # a stream on such a task has nothing left to say
AUTH_SCHEMES = {"bearer", "basic"}
NOTIFICATION_TOKEN_HEADER = "X-A2A-Notification-Token"
SIGNATURE_HEADER = "X-AMSG-Push-JWT"
JWKS_PATH = "/a2a/.well-known/jwks.json"

# JSON-RPC / A2A error codes used here
SERVER_ERROR, INVALID_PARAMS, TASK_NOT_FOUND, UNSUPPORTED_OPERATION = -32000, -32602, -32001, -32004

ToTask = Callable[[Bus, Thread, int], dict[str, Any]]
Send = Callable[[Bus, AgentRecord, AgentRecord, dict[str, Any]], Awaitable[dict[str, Any]]]
Post = Callable[[str, dict[str, str], bytes], int]
Resolve = Callable[[str, int], list[str]]


class RpcError(Exception):
    """A JSON-RPC error to answer with."""

    def __init__(self, code: int, message: str, http_status: int = 200) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class WebhookRefused(ValueError):
    """The webhook URL points somewhere the messenger won't POST to."""


@dataclass
class InboundLimits:
    streams_per_caller: int = 4
    streams_total: int = 64
    stream_seconds: float = 3600.0
    heartbeat_seconds: float = 15.0
    poll_seconds: float = 0.25
    refresh_seconds: float = 5.0          # look again even when no new message arrived
    log_events: int = 256                 # events kept per task for Last-Event-ID replay
    watched_tasks: int = 1000
    configs_per_task: int = 5
    configs_total: int = 2000
    queue_per_config: int = 32            # undelivered notifications kept per webhook
    max_attempts: int = 6
    backoff_seconds: float = 1.0
    backoff_max_seconds: float = 60.0
    push_timeout_seconds: float = 5.0
    push_body_bytes: int = 256_000
    jwt_seconds: int = 300
    allow_private_webhooks: bool = False  # private, loopback and CGNAT addresses; link-local is never allowed

    @classmethod
    def from_env(cls) -> InboundLimits:
        return cls(allow_private_webhooks=os.environ.get("AMSG_A2A_ALLOW_PRIVATE_WEBHOOKS", "0") == "1")


# ------------------------------------------------------------------ webhooks

def _resolve(host: str, port: int) -> list[str]:
    return [str(info[4][0]).split("%", 1)[0] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)]


def check_webhook(url: str, *, allow_private: bool, resolve: Resolve = _resolve) -> None:
    """Refuse webhook URLs that could reach the server's own network (SSRF) or carry credentials."""
    if not isinstance(url, str) or len(url) > 2048:
        raise WebhookRefused("use an absolute https URL of at most 2048 characters")
    if any(c < " " or c == "\x7f" for c in url):  # httpx won't send these (urlsplit drops some of them silently)
        raise WebhookRefused("use a URL without control characters")
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        raise WebhookRefused("use an absolute https URL without a user name or password")
    if parts.scheme == "http" and not allow_private:
        raise WebhookRefused("use https")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = resolve(parts.hostname, port)
    except (OSError, ValueError) as e:
        raise WebhookRefused(f"cannot resolve {parts.hostname}") from e
    if not addresses:
        raise WebhookRefused(f"cannot resolve {parts.hostname}")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as e:
            raise WebhookRefused(f"cannot resolve {parts.hostname}") from e
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise WebhookRefused("link-local, multicast and unspecified addresses are never allowed")
        if not allow_private and not ip.is_global:
            raise WebhookRefused("private, loopback and reserved addresses are not allowed")


def _header_safe(value: str) -> bool:
    """Visible ASCII and spaces only: what can go in an HTTP header value as is."""
    return value.isascii() and value.isprintable()


class HttpxPoster:
    """POST without following redirects and without reading the reply body."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self._client: httpx.Client | None = None

    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> int:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout, follow_redirects=False)
        try:
            with self._client.stream("POST", url, headers=headers, content=body) as r:
                return r.status_code
        except httpx.HTTPError as e:
            raise ConnectionError(type(e).__name__) from e
        except httpx.InvalidURL as e:  # not an HTTPError: a URL httpx won't send, now or on a retry
            raise ValueError(str(e)) from e


# ------------------------------------------------------------------ JWT

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def key_id(public_key: str) -> str:
    return hashlib.sha256(public_key.encode()).hexdigest()[:16]


def jwks(public_key: str) -> dict[str, Any]:
    """The server key as a JSON Web Key Set, for webhook receivers that verify push JWTs."""
    return {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": public_key, "kid": key_id(public_key),
                      "alg": "EdDSA", "use": "sig"}]}


def push_jwt(sign: Callable[[bytes], str], public_key: str, *, issuer: str, audience: str, task_id: str,
             config_id: str, body: bytes, now: float, ttl: int) -> str:
    """A compact EdDSA JWT that binds one notification body to this server, the webhook and the task."""
    header = {"alg": "EdDSA", "typ": "JWT", "kid": key_id(public_key)}
    claims = {"iss": issuer, "aud": audience, "iat": int(now), "exp": int(now) + ttl, "jti": uuid.uuid4().hex,
              "taskId": task_id, "configId": config_id, "body_sha256": hashlib.sha256(body).hexdigest()}
    signing_input = ".".join(_b64(json.dumps(p, separators=(",", ":")).encode()) for p in (header, claims))
    return f"{signing_input}.{sign(signing_input.encode())}"


def verify_push_jwt(token: str, body: bytes, public_key: str, *, audience: str, now: float,
                    leeway: int = 60) -> dict[str, Any]:
    """For webhook receivers (and tests): the JWT's claims, or ValueError if it doesn't hold for this body."""
    try:
        head_b64, claims_b64, sig = token.split(".")
        header = json.loads(_unb64(head_b64))
        claims = json.loads(_unb64(claims_b64))
    except ValueError as e:
        raise ValueError("malformed push JWT") from e
    if header.get("alg") != "EdDSA" or not verify_bytes(f"{head_b64}.{claims_b64}".encode(), sig, public_key):
        raise ValueError("bad push JWT signature")
    if claims.get("aud") != audience:
        raise ValueError("push JWT is for another webhook")
    if not claims.get("iat", now + leeway + 1) - leeway <= now <= claims.get("exp", 0) + leeway:
        raise ValueError("push JWT is expired or not yet valid")
    if claims.get("body_sha256") != hashlib.sha256(body).hexdigest():
        raise ValueError("push JWT does not match the body")
    return claims


# ------------------------------------------------------------------ events

class TaskWatch:
    """One task's A2A view and a bounded log of the events derived from it."""

    def __init__(self, task: dict[str, Any], limit: int) -> None:
        self.task_id: str = task["id"]
        self.context_id: str = task.get("contextId", task["id"])
        self.state: str = task["status"]["state"]
        self.artifacts: set[str] = {a["artifactId"] for a in task.get("artifacts") or []}
        self.events: deque[tuple[int, dict[str, Any]]] = deque(maxlen=limit)
        self.next_id = 1
        self.seen_seq = -1
        self.checked_at = 0.0
        self.streams = 0

    @property
    def last_id(self) -> int:
        return self.next_id - 1

    def _add(self, event: dict[str, Any]) -> None:
        self.events.append((self.next_id, event))
        self.next_id += 1

    def diff(self, task: dict[str, Any]) -> list[dict[str, Any]]:
        """Events for what changed since the last look: new artifacts first, then the status."""
        start = self.next_id
        for art in task.get("artifacts") or []:
            if art["artifactId"] not in self.artifacts:
                self.artifacts.add(art["artifactId"])
                self._add({"kind": "artifact-update", "taskId": self.task_id, "contextId": self.context_id,
                           "artifact": art, "append": False, "lastChunk": True})
        state = task["status"]["state"]
        if state != self.state:
            self.state = state
            self._add({"kind": "status-update", "taskId": self.task_id, "contextId": self.context_id,
                       "status": task["status"], "final": state in STOP_STATES})
        return [e for i, e in self.events if i >= start]

    def since(self, last_id: int) -> list[tuple[int, dict[str, Any]]] | None:
        """Events after last_id, or None when they are no longer all held (then send a snapshot)."""
        if last_id > self.last_id or last_id < 0:
            return None
        oldest = self.events[0][0] if self.events else self.next_id
        if last_id < oldest - 1:
            return None
        return [(i, e) for i, e in self.events if i > last_id]


@dataclass
class Delivery:
    body: bytes
    state: str
    next_at: float
    attempts: int = 0


@dataclass
class PushConfig:
    task_id: str
    owner: str
    config: dict[str, Any]
    issuer: str
    queue: deque[Delivery] = field(default_factory=deque)

    @property
    def config_id(self) -> str:
        return self.config["id"]

    def public(self) -> dict[str, Any]:
        cfg = {k: v for k, v in self.config.items() if k != "authentication"}
        auth = self.config.get("authentication")
        if auth:
            cfg["authentication"] = {"schemes": auth["schemes"]}  # credentials are never read back
        return {"taskId": self.task_id, "pushNotificationConfig": cfg}


def _jitter() -> float:
    return random.uniform(0.0, 0.1)


def _frame(event_id: str, rid: Any, result: dict[str, Any]) -> bytes:
    data = json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}, separators=(",", ":"))
    return f"id: {event_id}\ndata: {data}\n\n".encode()


# ------------------------------------------------------------------ the hub

class InboundA2A:
    """Inbound streams, resubscription and push notifications for one bus."""

    def __init__(self, bus: Bus, *, to_task: ToTask, send: Send, limits: InboundLimits | None = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 post: Post | None = None, resolve: Resolve = _resolve, jitter: Callable[[], float] = _jitter) -> None:
        self.bus = bus
        self.to_task = to_task
        self.send = send
        self.limits = limits or InboundLimits.from_env()
        self.clock = clock
        self.sleep = sleep
        self.post = post or HttpxPoster(self.limits.push_timeout_seconds)
        self.resolve = resolve
        self.jitter = jitter
        self.epoch = uuid.uuid4().hex[:8]  # event ids from an earlier process never match
        self.stats = {"delivered": 0, "retried": 0, "gave_up": 0, "dropped": 0, "refused": 0}
        self._watches: OrderedDict[str, TaskWatch] = OrderedDict()
        self._push: dict[str, OrderedDict[tuple[str, str], PushConfig]] = {}
        self._held: dict[str, int] = {}  # push slots held for sends in flight, by task id ("": a new task)
        self._streams: dict[str, int] = {}
        self._lock = threading.Lock()
        self._worker: asyncio.Task[None] | None = None
        self.background = True  # deliver pushes from a task on the running loop; tests drive deliver_due() instead

    # ------------------------------------------------------------ watching
    def _participant(self, caller: AgentRecord, task_id: Any) -> Thread:
        if not isinstance(task_id, str) or not task_id:
            raise RpcError(INVALID_PARAMS, "params.id is required")
        t = self.bus.get_thread(task_id)
        if caller.id not in t.participants:
            raise NotFound(f"no task {task_id!r}")
        return t

    def watch(self, task_id: str) -> TaskWatch:
        w = self._watches.get(task_id)
        if w is None:
            w = TaskWatch(self.to_task(self.bus, self.bus.get_thread(task_id), 0), self.limits.log_events)
            w.seen_seq, w.checked_at = self.bus.store.last_seq, self.clock()
            self._watches[task_id] = w
            self._evict()
        self._watches.move_to_end(task_id)
        return w

    def _evict(self) -> None:
        idle = [k for k, w in self._watches.items() if not w.streams and not self._push.get(k)]
        for k in idle[:max(0, len(self._watches) - self.limits.watched_tasks)]:
            del self._watches[k]

    def refresh(self, task_id: str, force: bool = False) -> list[dict[str, Any]]:
        """Diff the task against its last look, log the events and queue push notifications."""
        w = self.watch(task_id)
        now = self.clock()
        if not force and w.seen_seq == self.bus.store.last_seq and now - w.checked_at < self.limits.refresh_seconds:
            return []
        w.seen_seq, w.checked_at = self.bus.store.last_seq, now
        task = self.to_task(self.bus, self.bus.get_thread(task_id), 0)
        events = w.diff(task)
        if any(e["kind"] == "status-update" for e in events):
            self._enqueue(task_id, task)
        return events

    # ------------------------------------------------------------ dispatch
    async def handle(self, rid: Any, method: str, caller: AgentRecord, target: AgentRecord, params: dict[str, Any], *,
                     issuer: str, last_event_id: str | None = None,
                     is_disconnected: Callable[[], Awaitable[bool]] | None = None) -> tuple[str, Any]:
        """("stream", async iterator of SSE bytes) or ("result", JSON-RPC result). Raises RpcError."""
        if not isinstance(params, dict):
            raise RpcError(INVALID_PARAMS, "params must be an object")
        if method == "message/stream":
            return "stream", await self._message_stream(rid, caller, target, params, issuer, is_disconnected)
        if method == "tasks/resubscribe":
            return "stream", self._resubscribe(rid, caller, params, last_event_id, is_disconnected)
        if method == "message/send":
            push = self.parse_push((params.get("configuration") or {}).get("pushNotificationConfig"))
            return "result", await self._send_with_push(caller, target, params, push, issuer)
        if method == "tasks/pushNotificationConfig/set":
            return "result", self.push_set(caller, params, issuer)
        if method == "tasks/pushNotificationConfig/get":
            return "result", self.push_get(caller, params)
        if method == "tasks/pushNotificationConfig/list":
            return "result", self.push_list(caller, params)
        if method == "tasks/pushNotificationConfig/delete":
            self.push_delete(caller, params)
            return "result", None
        raise RpcError(UNSUPPORTED_OPERATION, f"method {method!r} not supported")

    def _check_capacity(self, caller: AgentRecord) -> None:
        if sum(self._streams.values()) >= self.limits.streams_total:
            raise RpcError(SERVER_ERROR, "too many open A2A streams on this server; try again later", 429)
        if self._streams.get(caller.id, 0) >= self.limits.streams_per_caller:
            raise RpcError(SERVER_ERROR, "too many open A2A streams for this caller; close one first", 429)

    def _release(self, caller: AgentRecord) -> None:
        left = self._streams.get(caller.id, 0) - 1
        if left > 0:
            self._streams[caller.id] = left
        else:
            self._streams.pop(caller.id, None)

    def open_streams(self, caller: AgentRecord | None = None) -> int:
        return self._streams.get(caller.id, 0) if caller else sum(self._streams.values())

    async def _message_stream(self, rid: Any, caller: AgentRecord, target: AgentRecord, params: dict[str, Any],
                              issuer: str, is_disconnected: Callable[[], Awaitable[bool]] | None) -> AsyncIterator[bytes]:
        msg = params.get("message")
        if not isinstance(msg, dict):
            raise RpcError(INVALID_PARAMS, "params.message is required")
        cfg = params.get("configuration") or {}
        push = self.parse_push(cfg.get("pushNotificationConfig"))
        if msg.get("taskId") and self._participant(caller, msg["taskId"]).state in TERMINAL:
            raise RpcError(UNSUPPORTED_OPERATION, "the task is finished and can't take new messages")
        self._check_capacity(caller)  # before sending, so a refused stream sends nothing
        task = await self._send_with_push(caller, target, {**params, "configuration": {**cfg, "blocking": False}}, push, issuer)
        task_id = task["id"]
        w = self.watch(task_id)
        self.refresh(task_id, force=True)
        snapshot = self.to_task(self.bus, self.bus.get_thread(task_id), int(cfg.get("historyLength", 20)))
        return self._stream(rid, caller, w, w.last_id, snapshot, is_disconnected)

    def _resubscribe(self, rid: Any, caller: AgentRecord, params: dict[str, Any], last_event_id: str | None,
                     is_disconnected: Callable[[], Awaitable[bool]] | None) -> AsyncIterator[bytes]:
        t = self._participant(caller, params.get("id"))
        self._check_capacity(caller)
        w = self.watch(t.id)
        self.refresh(t.id, force=True)
        after = self._parse_event_id(last_event_id)
        if after is not None and w.since(after) is not None:
            return self._stream(rid, caller, w, after, None, is_disconnected)  # replay what the client missed
        snapshot = self.to_task(self.bus, self.bus.get_thread(t.id), 0)
        return self._stream(rid, caller, w, w.last_id, snapshot, is_disconnected)

    def _parse_event_id(self, value: str | None) -> int | None:
        epoch, _, n = (value or "").strip().partition(".")
        # ASCII digits, bounded: isdigit() alone passes '²' (int() raises, so a resume became a 500) and '١' (read as 1)
        return int(n) if epoch == self.epoch and n.isascii() and n.isdigit() and len(n) <= 18 else None

    def _event_id(self, n: int) -> str:
        return f"{self.epoch}.{n}"

    async def _stream(self, rid: Any, caller: AgentRecord, w: TaskWatch, cursor: int, snapshot: dict[str, Any] | None,
                      is_disconnected: Callable[[], Awaitable[bool]] | None) -> AsyncIterator[bytes]:
        """SSE frames for one client. A slow client holds only a cursor into the shared, bounded log."""
        # Counted only once the body runs, so a response that never starts holds no slot.
        try:
            self._check_capacity(caller)
        except RpcError:
            return  # lost a race for the last slot after the handler's check: end the stream at once
        self._streams[caller.id] = self._streams.get(caller.id, 0) + 1
        w.streams += 1
        started = last_beat = self.clock()
        try:
            yield b"retry: 2000\n\n"
            if snapshot is not None:
                yield _frame(self._event_id(cursor), rid, snapshot)
                if snapshot["status"]["state"] in TERMINAL_A2A:
                    return
            while True:
                if is_disconnected is not None and await is_disconnected():
                    return
                try:
                    self.refresh(w.task_id)
                except NotFound:
                    return
                events = w.since(cursor)
                if events is None:  # fell behind the log: start again from a snapshot
                    cursor = w.last_id
                    task = self.to_task(self.bus, self.bus.get_thread(w.task_id), 0)
                    yield _frame(self._event_id(cursor), rid, task)
                    events = []
                for n, event in events:
                    cursor = n
                    yield _frame(self._event_id(n), rid, event)
                    if event["kind"] == "status-update" and event["final"]:
                        return
                if not events and cursor == w.last_id and w.state in TERMINAL_A2A:
                    return
                now = self.clock()
                if now - started >= self.limits.stream_seconds:
                    return
                if now - last_beat >= self.limits.heartbeat_seconds:
                    last_beat = now
                    yield b": ping\n\n"
                await self.sleep(self.limits.poll_seconds)
        finally:
            w.streams -= 1
            self._release(caller)

    # ------------------------------------------------------------ push config
    def parse_push(self, raw: Any) -> dict[str, Any] | None:
        """A validated PushNotificationConfig, or None when none was given."""
        if raw is None:
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get("url"), str):
            raise RpcError(INVALID_PARAMS, "pushNotificationConfig.url is required")
        cfg: dict[str, Any] = {"url": raw["url"]}
        for key, cap in (("id", 128), ("token", 512)):
            if raw.get(key) is not None:
                if not isinstance(raw[key], str) or not raw[key] or len(raw[key]) > cap:
                    raise RpcError(INVALID_PARAMS, f"pushNotificationConfig.{key} must be a string of at most {cap} characters")
                if key == "token" and not _header_safe(raw[key]):  # it is sent as a header
                    raise RpcError(INVALID_PARAMS, "pushNotificationConfig.token must be printable ASCII")
                cfg[key] = raw[key]
        auth = raw.get("authentication")
        if auth is not None:
            schemes = auth.get("schemes") if isinstance(auth, dict) else None
            if not isinstance(schemes, list) or not schemes or not all(isinstance(s, str) for s in schemes):
                raise RpcError(INVALID_PARAMS, "pushNotificationConfig.authentication.schemes must list schemes")
            if {s.lower() for s in schemes} - AUTH_SCHEMES:
                raise RpcError(INVALID_PARAMS, "supported push authentication schemes: Bearer, Basic")
            creds = auth.get("credentials")
            if creds is not None and (not isinstance(creds, str) or len(creds) > 4096 or not _header_safe(creds)):
                raise RpcError(INVALID_PARAMS, "pushNotificationConfig.authentication.credentials must be a printable ASCII string")
            cfg["authentication"] = {"schemes": schemes, **({"credentials": creds} if creds else {})}
        try:
            check_webhook(cfg["url"], allow_private=self.limits.allow_private_webhooks, resolve=self.resolve)
        except WebhookRefused as e:
            raise RpcError(INVALID_PARAMS, f"webhook URL refused: {e}") from e
        return cfg

    def _check_push_room(self, caller: AgentRecord, task_id: str, config_id: str) -> None:
        """Refuse a new config that wouldn't fit; slots held for sends in flight count as taken. Call with the lock held."""
        configs = self._push.get(task_id) or {}
        if (caller.id, config_id) in configs:
            return  # replacing one of the caller's configs takes no new slot
        if len(configs) + (self._held.get(task_id, 0) if task_id else 0) >= self.limits.configs_per_task:
            raise RpcError(SERVER_ERROR, f"at most {self.limits.configs_per_task} push configs per task")
        if sum(len(c) for c in self._push.values()) + sum(self._held.values()) >= self.limits.configs_total:
            raise RpcError(SERVER_ERROR, "too many push configs on this server")

    async def _send_with_push(self, caller: AgentRecord, target: AgentRecord, params: dict[str, Any],
                              push: dict[str, Any] | None, issuer: str) -> dict[str, Any]:
        """Send, registering the push config if one was given. Its slot is held before the send, so a config over the
        limit refuses the whole request before any work exists, and the caller's error never hides a task it started."""
        if not push:
            return await self.send(self.bus, caller, target, params)
        msg = params.get("message")
        known = msg.get("taskId") if isinstance(msg, dict) else None
        slot = known if isinstance(known, str) else ""
        with self._lock:
            self._check_push_room(caller, slot, push.get("id") or slot)
            self._held[slot] = self._held.get(slot, 0) + 1
        try:
            task = await self.send(self.bus, caller, target, params)
        except BaseException:
            with self._lock:
                self._release_hold(slot)
            raise
        self._set_push(caller, task["id"], push, issuer, held=slot)
        return task

    def _release_hold(self, slot: str) -> None:
        left = self._held.pop(slot, 0) - 1
        if left > 0:
            self._held[slot] = left

    def _set_push(self, caller: AgentRecord, task_id: str, cfg: dict[str, Any], issuer: str, held: str | None = None) -> PushConfig:
        """Add or replace the caller's config. held: the slot reserved before a send, whose limits were already checked."""
        cfg = {**cfg, "id": cfg.get("id") or task_id}
        with self._lock:
            if held is not None:
                self._release_hold(held)  # the hold becomes the config itself, under the same lock
            configs = self._push.setdefault(task_id, OrderedDict())
            key = (caller.id, cfg["id"])
            if key not in configs:
                if held is None:
                    self._check_push_room(caller, task_id, cfg["id"])
                configs[key] = PushConfig(task_id, caller.id, cfg, issuer)
            else:
                configs[key].config, configs[key].issuer = cfg, issuer
            pc = configs[key]
        self.watch(task_id)
        self._ensure_worker()
        return pc

    def push_set(self, caller: AgentRecord, params: dict[str, Any], issuer: str) -> dict[str, Any]:
        t = self._participant(caller, params.get("taskId"))
        cfg = self.parse_push(params.get("pushNotificationConfig"))
        if cfg is None:
            raise RpcError(INVALID_PARAMS, "pushNotificationConfig is required")
        return self._set_push(caller, t.id, cfg, issuer).public()

    def _own(self, caller: AgentRecord, task_id: str) -> list[PushConfig]:
        with self._lock:
            return [pc for (owner, _), pc in (self._push.get(task_id) or {}).items() if owner == caller.id]

    def push_get(self, caller: AgentRecord, params: dict[str, Any]) -> dict[str, Any]:
        t = self._participant(caller, params.get("id"))
        wanted = params.get("pushNotificationConfigId")
        own = self._own(caller, t.id)
        match = [pc for pc in own if pc.config_id == wanted] if wanted else own[:1]
        if not match:
            raise RpcError(INVALID_PARAMS, "no such push notification config for this task")
        return match[0].public()

    def push_list(self, caller: AgentRecord, params: dict[str, Any]) -> list[dict[str, Any]]:
        t = self._participant(caller, params.get("id"))
        return [pc.public() for pc in self._own(caller, t.id)]

    def push_delete(self, caller: AgentRecord, params: dict[str, Any]) -> None:
        t = self._participant(caller, params.get("id"))
        wanted = params.get("pushNotificationConfigId")
        if not isinstance(wanted, str) or not wanted:
            raise RpcError(INVALID_PARAMS, "params.pushNotificationConfigId is required")
        with self._lock:
            configs = self._push.get(t.id, OrderedDict())
            if configs.pop((caller.id, wanted), None) is None:
                raise RpcError(INVALID_PARAMS, "no such push notification config for this task")
            if not configs:
                self._push.pop(t.id, None)

    # ------------------------------------------------------------ delivery
    def _body(self, task: dict[str, Any]) -> bytes:
        body = json.dumps(task, separators=(",", ":")).encode()
        if len(body) > self.limits.push_body_bytes:  # too big: the receiver fetches the rest with tasks/get
            keep = {k: task[k] for k in ("kind", "id", "contextId", "status") if k in task}
            keep["status"] = {k: v for k, v in task["status"].items() if k != "message"}
            body = json.dumps(keep, separators=(",", ":")).encode()
        return body

    def _enqueue(self, task_id: str, task: dict[str, Any]) -> None:
        body, now = self._body(task), self.clock()
        with self._lock:
            for pc in (self._push.get(task_id) or {}).values():
                if len(pc.queue) >= self.limits.queue_per_config:
                    pc.queue.popleft()
                    self.stats["dropped"] += 1
                pc.queue.append(Delivery(body, task["status"]["state"], now))

    def pending(self) -> int:
        with self._lock:
            return sum(len(pc.queue) for configs in self._push.values() for pc in configs.values())

    def deliver_due(self) -> int:
        """Send every notification that is due, oldest first per webhook. Returns how many were delivered."""
        delivered = 0
        with self._lock:
            configs = [pc for c in self._push.values() for pc in c.values()]
        for pc in configs:
            while True:
                with self._lock:
                    if not pc.queue or pc.queue[0].next_at > self.clock():
                        break
                    d = pc.queue[0]
                outcome = self._attempt(pc, d)
                with self._lock:
                    if outcome == "retry":
                        d.attempts += 1
                        if d.attempts < self.limits.max_attempts:
                            self.stats["retried"] += 1
                            backoff = min(self.limits.backoff_seconds * 2 ** (d.attempts - 1), self.limits.backoff_max_seconds)
                            d.next_at = self.clock() + backoff * (1 + self.jitter())
                            break
                        outcome = "gave_up"
                    if pc.queue and pc.queue[0] is d:
                        pc.queue.popleft()
                    self.stats[outcome] += 1
                    delivered += outcome == "delivered"
        return delivered

    def _headers(self, pc: PushConfig, body: bytes) -> dict[str, str]:
        jwt = push_jwt(self.bus.signer.sign_bytes, self.bus.signer.public_key, issuer=pc.issuer, audience=pc.config["url"],
                       task_id=pc.task_id, config_id=pc.config_id, body=body, now=self.clock(), ttl=self.limits.jwt_seconds)
        headers = {"Content-Type": "application/json", "User-Agent": "agentsmessenger-a2a-push", SIGNATURE_HEADER: jwt}
        if pc.config.get("token"):
            headers[NOTIFICATION_TOKEN_HEADER] = pc.config["token"]
        auth = pc.config.get("authentication") or {}
        schemes = [s.lower() for s in auth.get("schemes", [])]
        creds = auth.get("credentials")
        if "bearer" in schemes:
            headers["Authorization"] = f"Bearer {creds or jwt}"
        elif "basic" in schemes and creds:
            headers["Authorization"] = f"Basic {creds}"
        return headers

    def _attempt(self, pc: PushConfig, d: Delivery) -> str:
        try:  # resolve again at send time: the name may point somewhere else now
            check_webhook(pc.config["url"], allow_private=self.limits.allow_private_webhooks, resolve=self.resolve)
        except WebhookRefused:
            return "refused"
        try:
            status = self.post(pc.config["url"], self._headers(pc, d.body), d.body)
        except OSError:
            return "retry"
        except ValueError:  # the request can't be built (a header or URL httpx won't send): a retry fails the same way
            return "gave_up"
        if 200 <= status < 300:
            return "delivered"
        return "retry" if status >= 500 or status in (408, 425, 429) else "gave_up"

    # ------------------------------------------------------------ worker
    def _active(self) -> list[str]:
        with self._lock:
            tasks = list(self._push)
            busy = {pc.task_id for c in self._push.values() for pc in c.values() if pc.queue}
        return [t for t in tasks if t in busy or (self._watches.get(t) and self._watches[t].state not in TERMINAL_A2A)]

    def _ensure_worker(self) -> None:
        if not self.background or (self._worker is not None and not self._worker.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (a direct call in tests): the caller drives refresh() and deliver_due()
        self._worker = loop.create_task(self._run())

    async def _run(self) -> None:
        while active := self._active():
            for task_id in active:
                try:
                    self.refresh(task_id)
                except NotFound:
                    with self._lock:
                        self._push.pop(task_id, None)
            if self.pending():
                await asyncio.to_thread(self.deliver_due)
            await self.sleep(max(self.limits.poll_seconds, 1.0))


# ------------------------------------------------------------------ HTTP

def wants_push(params: Any) -> bool:
    cfg = params.get("configuration") if isinstance(params, dict) else None
    return isinstance(cfg, dict) and cfg.get("pushNotificationConfig") is not None


def mount_inbound(app: FastAPI, inbound: InboundA2A) -> None:
    @app.get(JWKS_PATH, tags=["a2a"])
    def push_jwks() -> dict[str, Any]:
        """The key that signs A2A push notifications (the X-AMSG-Push-JWT header)."""
        return jwks(inbound.bus.signer.public_key)


async def respond(inbound: InboundA2A, rid: Any, method: str, caller: AgentRecord, target: AgentRecord,
                  params: dict[str, Any], request: Request) -> Response:
    """Answer a streaming or push method. Bus errors propagate to the JSON-RPC handler's own mapping."""
    try:
        kind, value = await inbound.handle(rid, method, caller, target, params,
                                           issuer=f"{str(request.base_url).rstrip('/')}/a2a/{target.name}",
                                           last_event_id=request.headers.get("last-event-id"),
                                           is_disconnected=request.is_disconnected)
    except RpcError as e:
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": e.code, "message": e.message}},
                            status_code=e.http_status)
    if kind == "stream":
        return StreamingResponse(value, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": value})
