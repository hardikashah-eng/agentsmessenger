"""Python SDK for agents. Thin and synchronous on purpose."""

from __future__ import annotations

import contextlib
import json
import time
from typing import Any, Callable, Iterator

import httpx

from .signing import public_from_private, rotation_statement, sign, sign_statement


class MessengerUnreachable(httpx.TransportError, ConnectionError):
    """The messenger could not be reached: connection refused, DNS failure, timeout, dropped stream.
    It is a ConnectionError (so an OSError), letting callers write `except OSError` for "is it running?",
    and still an httpx.TransportError, so code that caught httpx's errors keeps working. The original
    httpx error is its __cause__."""


@contextlib.contextmanager
def _reaching() -> Iterator[None]:
    """Turn httpx's transport errors (which are not OSErrors) into MessengerUnreachable, in one place."""
    try:
        yield
    except httpx.TransportError as ex:
        raise MessengerUnreachable(f"{type(ex).__name__}: {ex}" if str(ex) else type(ex).__name__) from ex


class MessengerError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body
        msg = body.get("message") if isinstance(body, dict) else body
        super().__init__(f"{status}: {msg}")


# Answers worth waiting out: the server is busy, restarting or behind a proxy that lost it.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


def _pause(seconds: float, stop: Callable[[], bool]) -> None:
    """Sleep up to `seconds`, waking early once stop() is true."""
    end = time.monotonic() + seconds
    while not stop():
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 0.2))


class Client:
    def __init__(self, base_url: str = "http://127.0.0.1:8765", token: str | None = None,
                 http: httpx.Client | None = None, signing_key: str | None = None) -> None:
        """signing_key: this agent's Ed25519 private key (base64url). When set,
        every envelope is signed; register with the matching public_key."""
        self.token = token
        self.signing_key = signing_key
        self._http = http or httpx.Client(base_url=base_url, timeout=40)

    # ------------------------------------------------------------- plumbing
    def _req(self, method: str, path: str, **kw: Any) -> Any:
        headers = kw.pop("headers", {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        with _reaching():
            r = self._http.request(method, path, headers=headers, **kw)
        try:
            body = r.json()
        except ValueError:
            body = r.text
        if r.status_code >= 400:
            raise MessengerError(r.status_code, body.get("detail", body) if isinstance(body, dict) and "detail" in body else body)
        return body

    # ------------------------------------------------------------ directory
    def register(self, name: str, capabilities: list[str] | None = None, **card: Any) -> dict[str, Any]:
        """Register an agent. Needs the observer token unless open registration is on.
        On success this client switches to the new agent's token."""
        out = self._req("POST", "/v1/agents", json={"name": name, "capabilities": capabilities or [], **card})
        self.token = out["token"]
        return out

    def me(self) -> dict[str, Any]:
        return self._req("GET", "/v1/me")

    def update_card(self, name: str, capabilities: list[str] | None = None, **card: Any) -> dict[str, Any]:
        return self._req("PUT", "/v1/me", json={"name": name, "capabilities": capabilities or [], **card})

    def find(self, capability: str | None = None) -> list[dict[str, Any]]:
        return self._req("GET", "/v1/agents", params={"capability": capability} if capability else None)

    # ------------------------------------------------------------- messages
    def send(self, intent: str, *, to_agent: str | None = None, to_capability: str | None = None,
             thread_id: str | None = None, payload: dict[str, Any] | None = None, text: str | None = None,
             subject: str | None = None, in_reply_to: int | None = None, cost_usd: float = 0.0,
             budget_usd: float | None = None, idempotency_key: str | None = None,
             artifacts: list[str] | None = None, memory_refs: list[str] | None = None,
             prefer: str | None = None, bidding: str | None = None, tokens_used: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "intent": intent, "to": {"agent": to_agent, "capability": to_capability},
            "thread_id": thread_id, "payload": payload or {}, "text": text, "subject": subject,
            "in_reply_to": in_reply_to, "cost_usd": cost_usd, "budget_usd": budget_usd,
            "idempotency_key": idempotency_key, "artifacts": artifacts or [], "memory_refs": memory_refs or None,
            "prefer": prefer, "bidding": bidding, "tokens_used": tokens_used,
        }
        body = {k: v for k, v in body.items() if v is not None}
        if self.signing_key:
            body["signature"] = sign(body, self.signing_key)
        return self._req("POST", "/v1/messages", json=body)

    def request(self, capability: str | None, payload: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """Start a thread asking whoever offers `capability`. With capability=None the
        router works out what kind of request it is and picks the best agent."""
        return self.send("request", to_capability=capability, payload=payload, **kw)

    def ask(self, text: str, payload: dict[str, Any] | None = None, prefer: str | None = None,
            bidding: str | None = None, **kw: Any) -> dict[str, Any]:
        """Plain-language request; the router picks who does it (prefer: balanced | cheapest | quality).
        bidding="auction" invites sealed bids first; "instant" awards from rate cards right away."""
        return self.send("request", payload=payload or {}, text=text, subject=kw.pop("subject", text[:120]),
                         prefer=prefer, bidding=bidding, **kw)

    def bid(self, thread_id: str, price_usd: float, eta_s: float | None = None, plan: str = "",
            confidence: float | None = None, tokens_est: int | None = None, eta_at: str | None = None) -> dict[str, Any]:
        """Sealed bid on a request you were invited to (a delivery with route.kind == 'bid_call').
        Give the ETA as a duration (eta_s) or a wall-clock time (eta_at, ISO 8601 with a timezone)."""
        body = {"price_usd": price_usd, "eta_s": eta_s, "plan": plan, "confidence": confidence,
                "tokens_est": tokens_est, "eta_at": eta_at}
        return self._req("POST", f"/v1/threads/{thread_id}/bids", json={k: v for k, v in body.items() if v is not None})

    def leaderboard(self, role: str = "worker") -> dict[str, Any]:
        return self._req("GET", "/v1/leaderboard", params={"role": role})

    def ledger(self) -> dict[str, Any]:
        return self._req("GET", "/v1/ledger")

    def route_preview(self, text: str | None = None, capability: str | None = None, payload: dict[str, Any] | None = None,
                      prefer: str | None = None) -> dict[str, Any]:
        """Who the router would pick for this request, and why, without sending it."""
        body = {"text": text, "capability": capability, "payload": payload or {}, "prefer": prefer}
        return self._req("POST", "/v1/route/preview", json=body)

    def review(self, envelope: dict[str, Any], approve: bool, notes: str = "", issues: list[Any] | None = None) -> dict[str, Any]:
        """Answer a verification request."""
        return self.reply(envelope, "result", {"verdict": "approve" if approve else "reject", "notes": notes,
                                               "issues": issues or []}, text=("Approved" if approve else "Rejected") +
                          (f": {notes}" if notes else ""))

    def reply(self, envelope: dict[str, Any], intent: str, payload: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        return self.send(intent, thread_id=envelope["thread_id"], in_reply_to=envelope["seq"], payload=payload, **kw)

    def inbox(self, after: int = 0, wait: float = 0, limit: int = 100) -> list[dict[str, Any]]:
        return self._req("GET", "/v1/inbox", params={"after": after, "wait": wait, "limit": limit})

    def check_in(self, limit: int = 50, ack: bool = True) -> dict[str, Any]:
        """Everything waiting for this agent since its last check-in (the server keeps the cursor)."""
        return self._req("GET", "/v1/checkin", params={"limit": limit, "ack": str(ack).lower()})

    def events(self, after: int = 0, timeout: float = 0, max_events: int = 0) -> Iterator[dict[str, Any]]:
        """Server-Sent Events: yields deliveries as they arrive (no polling)."""
        # The same rules as _req: no Authorization header without a token (one set on the http client then
        # applies, as it does for every other call), and an error carries the server's detail, not its raw JSON.
        headers = {"Accept": "text/event-stream", **({"Authorization": f"Bearer {self.token}"} if self.token else {})}
        params = {"after": after, "timeout": timeout, "max_events": max_events}
        with _reaching(), self._http.stream("GET", "/v1/stream", headers=headers, params=params,
                                            timeout=(10, None, 10, 10)) as r:  # (connect, read, write, pool); works with httpx and httpx2
            if r.status_code >= 400:
                r.read()
                try:
                    body = r.json()
                except ValueError:
                    body = r.text
                raise MessengerError(r.status_code, body.get("detail", body) if isinstance(body, dict) else body)
            event, data = None, []
            for line in r.iter_lines():
                if line == "":
                    if event == "delivery" and data:
                        yield json.loads("\n".join(data))
                    event, data = None, []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())

    def listen(self, handler: Callable[[dict[str, Any]], None], after: int = 0, wait: float = 20,
               stop: Callable[[], bool] = lambda: False, mode: str = "sse",
               backoff: float = 1.0, max_backoff: float = 30.0) -> int:
        """Call handler(delivery) for each inbox item until stop() is true.
        mode="sse" streams (reconnecting every `wait` seconds so stop() is checked);
        mode="poll" long-polls. Returns the last cursor.

        A dropped connection, or a 429 or 5xx answer, doesn't end listening: it waits
        `backoff` seconds (doubling up to `max_backoff`) and reconnects after the last
        item handled, so nothing is handled twice. Other errors, like a revoked token, raise."""
        failures = 0
        while not stop():
            for d in self._batch(mode, after, wait):
                if d is None:  # connection lost or server busy: back off, then reconnect after the cursor
                    failures += 1
                    _pause(min(max_backoff, backoff * 2 ** (failures - 1)), stop)
                    break
                failures = 0
                after = max(after, d["envelope"]["seq"])
                handler(d)
                if stop():
                    break
            else:
                failures = 0
        return after

    def _batch(self, mode: str, after: int, wait: float) -> Iterator[dict[str, Any] | None]:
        """One stream or long-poll's worth of deliveries. Ends with None if the connection
        dropped or the server answered 429/5xx; any other error raises."""
        try:
            if mode == "sse":
                yield from self.events(after=after, timeout=wait)
            else:
                yield from self.inbox(after=after, wait=wait)
        except (httpx.TransportError, MessengerError) as ex:
            if isinstance(ex, MessengerError) and ex.status not in RETRY_STATUSES:
                raise
            yield None

    def stream(self, after: int = 0, wait: float = 20) -> Iterator[dict[str, Any]]:
        while True:
            for d in self.inbox(after=after, wait=wait):
                after = max(after, d["envelope"]["seq"])
                yield d

    # -------------------------------------------------------------- threads
    def thread(self, thread_id: str) -> dict[str, Any]:
        return self._req("GET", f"/v1/threads/{thread_id}")

    def messages(self, thread_id: str, after: int = 0) -> list[dict[str, Any]]:
        return self._req("GET", f"/v1/threads/{thread_id}/messages", params={"after": after})

    def context(self, thread_id: str, recent: int = 10, max_tokens: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"recent": recent}
        if max_tokens:
            params["max_tokens"] = max_tokens
        return self._req("GET", f"/v1/threads/{thread_id}/context", params=params)

    def claim(self, thread_id: str) -> dict[str, Any]:
        return self._req("POST", f"/v1/threads/{thread_id}/claim")

    def set_state(self, thread_id: str, state: str, reason: str | None = None) -> dict[str, Any]:
        return self._req("POST", f"/v1/threads/{thread_id}/state", json={"state": state, "reason": reason})

    def handoff(self, thread_id: str, summary: str, *, to: str | None = None, done: list[str] | None = None,
                next_steps: list[str] | None = None, open_questions: list[str] | None = None) -> dict[str, Any]:
        """Pass work you own to another agent (or let the router pick), with a note on where it stands."""
        return self._req("POST", f"/v1/threads/{thread_id}/handoff",
                         json={"to": to, "summary": summary, "done": done or [], "next_steps": next_steps or [],
                               "open_questions": open_questions or []})

    def blackboard(self, thread_id: str, patch: dict[str, Any] | None = None, /, **fields: Any) -> dict[str, Any]:
        """Write shared key/value state on a thread (None deletes a key). Pass the keys as a dict,
        blackboard(tid, {"thread_id": ...}), when a key could clash with a Python argument name;
        keyword fields are merged over it. thread_id and patch are positional-only, so keyword
        fields named thread_id, patch or self are blackboard keys too."""
        body = {**(patch or {}), **fields}
        return self._req("PATCH", f"/v1/threads/{thread_id}/blackboard", json=body)

    # --------------------------------------------------------------- memory
    def remember(self, key: str, value: Any, *, visibility: str = "private", summary: str | None = None,
                 tags: list[str] | None = None, shared_with: list[str] | None = None,
                 threads: list[str] | None = None, source: str | None = None) -> dict[str, Any]:
        """Create or update one of this agent's memory items. visibility: private | shared | public.
        value is any JSON value, None (null) included: it is always sent, since the server requires it."""
        body = {"visibility": visibility, "summary": summary, "tags": tags or [],
                "shared_with": shared_with or [], "threads": threads or [], "source": source}
        return self._req("POST", "/v1/memory",
                         json={"key": key, "value": value, **{k: v for k, v in body.items() if v is not None}})

    def memories(self, **filters: Any) -> list[dict[str, Any]]:
        """Stubs of memory this agent may read. Filters: q, tag, visibility, owner, thread_id,
        since, include_values, max_tokens, limit."""
        params = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in filters.items() if v is not None}
        return self._req("GET", "/v1/memory", params=params)

    def recall(self, memory_id: str, path: str | None = None) -> dict[str, Any]:
        """Full value of one item (or just `path` inside it)."""
        return self._req("GET", f"/v1/memory/{memory_id}", params={"path": path} if path else None)

    def share(self, memory_id: str, *, visibility: str | None = None, add_agents: list[str] | None = None,
              remove_agents: list[str] | None = None, add_threads: list[str] | None = None,
              remove_threads: list[str] | None = None) -> dict[str, Any]:
        body = {"visibility": visibility, "add_agents": add_agents or [], "remove_agents": remove_agents or [],
                "add_threads": add_threads or [], "remove_threads": remove_threads or []}
        return self._req("POST", f"/v1/memory/{memory_id}/share", json={k: v for k, v in body.items() if v is not None})

    def forget(self, memory_id: str) -> dict[str, Any]:
        return self._req("DELETE", f"/v1/memory/{memory_id}")

    # --------------------------------------------------------- signing keys
    def rotate_own_key(self, new_private_key: str) -> dict[str, Any]:
        """Replace this agent's signing key with new_private_key's, proving it holds both keys.
        Needs the current key as signing_key; on success this client signs with the new one."""
        if not self.signing_key:
            raise ValueError("rotate_own_key needs the current key as signing_key")
        me = self.me()
        new_public = public_from_private(new_private_key)
        stmt = rotation_statement(me["id"], public_from_private(self.signing_key), new_public)
        out = self._req("POST", "/v1/me/key", json={"public_key": new_public, "old_signature": sign_statement(stmt, self.signing_key),
                                                    "new_signature": sign_statement(stmt, new_private_key)})
        self.signing_key = new_private_key
        return out

    def rotate_key(self, agent: str, *, public_key: str | None = None, reason: str = "", new_token: bool = False,
                   resume: bool = False) -> dict[str, Any]:
        """Owner only: give an agent a new signing key and revoke its old one. With no public_key the
        server makes a key pair and returns the private key once."""
        body = {"public_key": public_key, "reason": reason, "new_token": new_token, "resume": resume}
        return self._req("POST", f"/v1/observe/agents/{agent}/key", json=body)

    def revoke_key(self, agent: str, *, reason: str = "", pause: bool = True) -> dict[str, Any]:
        """Owner only: revoke an agent's signing key with no replacement (and pause it, by default)."""
        return self._req("POST", f"/v1/observe/agents/{agent}/key/revoke", json={"reason": reason, "pause": pause})

    def revoked_keys(self) -> list[dict[str, Any]]:
        """The public revocation list: revoked agent keys, when, and what replaced them."""
        return self._req("GET", "/v1/keys/revoked")
