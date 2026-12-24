"""Delegated tokens: a short-lived token that lets someone act as an agent in one thread only (MSG-15).

An agent's own token (am_...) works everywhere that agent can go. That is too much to hand to a helper:
a sandboxed run the agent starts, a CI job that posts its result, a contractor's script, a cloud agent
working one task. A delegated token (amd_...) is the safe thing to hand over instead.

- **Scoped to one thread.** It sends and reads in the thread it was issued for and nowhere else. It is
  not an agent token, so every other endpoint refuses it (401). It can't issue further tokens.
  An idempotency key the agent already used in another thread is refused (409): a repeated key would
  otherwise hand back that thread's envelope.
- **Limited intents.** By default it may send progress (`inform`), a `result` or an `error`. The issuer
  can widen or narrow that list.
- **Acts on behalf of someone, enforced.** Each token names who the work is for (`on_behalf_of`, e.g.
  the person who asked). Every envelope sent with it carries that name: the server fills it in when it is
  missing, and refuses a different one. An agent issuing a token for itself can't invent a principal: it
  may name only itself, or someone a message in that thread was already sent on behalf of.
- **Expires.** One hour by default, at most 24 hours, and it stops working when the thread closes or the
  issuer revokes it. The owner can see and revoke every token; an agent sees and revokes its own.
- **No more than the agent itself.** Everything the bus checks for the agent (participation, pauses,
  budgets, cost caps, signatures) still applies. An agent with a signing key must have its envelopes
  signed, so a helper of a signing agent needs the key, and the server never edits a signed envelope.

Endpoints:

    POST   /v1/observe/delegations          owner issues a token for an agent in a thread
    GET    /v1/observe/delegations          owner lists tokens (active and recently ended)
    DELETE /v1/observe/delegations/{id}     owner revokes one
    POST   /v1/me/delegations               an agent issues a token for itself in a thread it is in
    GET    /v1/me/delegations               an agent lists its own tokens
    DELETE /v1/me/delegations/{id}          an agent revokes one of its own
    GET    /v1/delegated                    with the delegated token: what it may do, and the thread
    GET    /v1/delegated/messages           with the delegated token: the thread's messages
    POST   /v1/delegated/messages           with the delegated token: send into the thread

Tokens are stored hashed (settings rows `delegation:<sha256>`); the token itself is shown once.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import Body, Depends, FastAPI, Header
from pydantic import BaseModel, Field, ValidationError

from .guards import Forbidden, GuardError, NotFound
from .models import TERMINAL, AgentRecord, Delivery, Envelope, EnvelopeIn, Intent, Thread, utcnow

if TYPE_CHECKING:
    from .bus import Bus

PREFIX = "delegation:"
TOKEN_PREFIX = "amd_"
HUMAN = "human"
DEFAULT_TTL_MINUTES = 60
MAX_TTL_MINUTES = 24 * 60
MAX_ACTIVE_PER_AGENT = 20
KEEP_ENDED = timedelta(days=1)       # ended tokens stay listed this long, then are removed
SENT_LOG = 50                        # envelope seqs kept per token, newest last
DEFAULT_INTENTS = (Intent.inform, Intent.result, Intent.error)


class Grant(BaseModel):
    """What a delegated token may do. Never holds the token itself."""

    id: str
    agent_id: str
    agent_name: str
    thread_id: str
    on_behalf_of: str
    intents: list[Intent]
    can_read: bool = True
    note: str = ""
    issued_by: str                       # "human" (the owner) or the issuing agent's id
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    uses: int = 0
    last_used_at: datetime | None = None
    sent: list[int] = Field(default_factory=list, description="seqs of envelopes sent with this token, newest last")

    def status(self, thread: Thread | None, now: datetime | None = None) -> str:
        """active, revoked, expired or thread_closed."""
        if self.revoked_at is not None:
            return "revoked"
        if (now or utcnow()) >= self.expires_at:
            return "expired"
        if thread is None or thread.state in TERMINAL:
            return "thread_closed"
        return "active"


class DelegationIn(BaseModel):
    """An agent issuing a token for itself."""

    thread_id: str = Field(min_length=1, max_length=100)
    on_behalf_of: str | None = Field(None, min_length=1, max_length=200,
                                     description="who the work is for; omit for yourself. Only yourself, or someone a message "
                                                 "in this thread was already sent on behalf of")
    intents: list[Intent] | None = Field(None, max_length=8, description="intents the token may send; default inform, result, error")
    can_read: bool = Field(True, description="whether the token may read the thread")
    ttl_minutes: int = Field(DEFAULT_TTL_MINUTES, ge=1, le=MAX_TTL_MINUTES, description="minutes until it expires (at most 24 hours)")
    note: str = Field("", max_length=200, description="what the token is for, shown in the list")


class OwnerDelegationIn(DelegationIn):
    """The owner issuing a token for one of their agents."""

    agent: str = Field(min_length=1, max_length=100, description="agent name or id")
    on_behalf_of: str = Field(min_length=1, max_length=200, description="who the work is for, e.g. the person who asked")


class Issued(BaseModel):
    grant: Grant
    token: str = Field(description="shown once; send it as `Authorization: Bearer <token>` to /v1/delegated")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _in_thread(agent: AgentRecord, t: Thread) -> bool:
    return agent.id in t.participants or agent.id in (t.owner, t.assigned_to)


class Delegations:
    """Issues, checks and revokes delegated tokens. Kept in the store's settings table."""

    def __init__(self, bus: "Bus") -> None:
        self.bus = bus
        self.store = bus.store

    # ---------------------------------------------------------------- storage
    def _all(self) -> list[tuple[str, Grant]]:
        return [(k, Grant.model_validate_json(v)) for k, v in self.store.settings_with_prefix(PREFIX)]

    def _save(self, key: str, grant: Grant) -> None:
        self.store.set_setting(key, grant.model_dump_json())

    def _find(self, grant_id: str) -> tuple[str, Grant]:
        for key, g in self._all():
            if g.id == grant_id:
                return key, g
        raise NotFound(f"no delegated token {grant_id!r}")

    def _thread_or_none(self, thread_id: str) -> Thread | None:
        return self.store.get_thread(thread_id)

    def _prune(self, now: datetime) -> None:
        """Drop tokens that ended more than a day ago, so the list and the table stay small."""
        for key, g in self._all():
            ended = g.revoked_at or (g.expires_at if now >= g.expires_at else None)
            if ended is not None and now - ended > KEEP_ENDED:
                self.store.delete_setting(key)

    # ------------------------------------------------------------------ issue
    def issue(self, agent: AgentRecord, body: DelegationIn, issued_by: str, now: datetime | None = None) -> Issued:
        """Issue a token for `agent` in body.thread_id. issued_by is "human" for the owner, else the agent's own id."""
        now = now or utcnow()
        t = self.bus.get_thread(body.thread_id)
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}; a token for it would never work")
        if not _in_thread(agent, t):
            raise GuardError("not_in_thread", f"{agent.name} isn't working on this thread; assign it to {agent.name} first")
        principal = body.on_behalf_of
        if issued_by != HUMAN:
            principal = self._principal_for_agent(agent, t, principal)
        if not principal:
            raise GuardError("on_behalf_of_required", "say who the work is for (on_behalf_of)", 422)
        self._prune(now)
        active = [g for _, g in self._all() if g.agent_id == agent.id and g.status(self._thread_or_none(g.thread_id), now) == "active"]
        if len(active) >= MAX_ACTIVE_PER_AGENT:
            raise GuardError("too_many_delegations", f"{agent.name} already has {len(active)} active delegated tokens; revoke some first", 429)
        intents = list(dict.fromkeys(body.intents)) if body.intents is not None else list(DEFAULT_INTENTS)
        if not intents:
            raise GuardError("no_intents", "a token that can send nothing: give at least one intent", 422)
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        grant = Grant(id="dl_" + secrets.token_hex(6), agent_id=agent.id, agent_name=agent.name, thread_id=t.id,
                      on_behalf_of=principal, intents=intents, can_read=body.can_read, note=body.note.strip(),
                      issued_by=issued_by, created_at=now, expires_at=now + timedelta(minutes=body.ttl_minutes))
        self._save(PREFIX + _hash(token), grant)
        return Issued(grant=grant, token=token)

    def _principal_for_agent(self, agent: AgentRecord, t: Thread, wanted: str | None) -> str:
        """An agent may delegate on behalf of itself, or of someone the thread already carries work for."""
        if wanted is None or wanted in (agent.name, agent.id):
            return agent.name
        known = {e.on_behalf_of for e in self.store.thread_messages(t.id, 0, 10_000) if e.on_behalf_of}
        if wanted not in known:
            raise Forbidden(f"you can delegate on behalf of yourself, or of someone this thread already has work for "
                            f"({', '.join(sorted(known)) or 'nobody yet'})")
        return wanted

    # ------------------------------------------------------------------- check
    def authenticate(self, token: str | None, now: datetime | None = None) -> tuple[str, Grant, AgentRecord]:
        """The grant and agent behind a delegated token; 401 unless it is active right now."""
        if not token or not token.startswith(TOKEN_PREFIX):
            raise GuardError("delegated_token_required", "send a delegated token (amd_...) as the bearer token", 401)
        key = PREFIX + _hash(token)
        raw = self.store.get_setting(key)
        if raw is None:
            raise GuardError("invalid_delegated_token", "unknown delegated token", 401)
        grant = Grant.model_validate_json(raw)
        st = grant.status(self._thread_or_none(grant.thread_id), now)
        if st != "active":
            raise GuardError("delegation_ended", f"this delegated token no longer works ({st.replace('_', ' ')})", 401)
        agent = self.store.get_agent(grant.agent_id)
        if agent is None:
            raise GuardError("delegation_ended", "the agent behind this token was removed", 401)
        return key, grant, agent

    # ------------------------------------------------------------------- use
    def describe(self, token: str | None, now: datetime | None = None) -> dict[str, Any]:
        _, grant, agent = self.authenticate(token, now)
        t = self.bus.get_thread(grant.thread_id)
        return {"grant": grant.model_dump(mode="json", exclude={"sent"}),
                "thread": self.bus.redact(t, agent.id).model_dump(mode="json") if grant.can_read else {"id": t.id, "state": t.state.value}}

    def read(self, token: str | None, after: int = 0, now: datetime | None = None) -> list[Delivery]:
        _, grant, agent = self.authenticate(token, now)
        if not grant.can_read:
            raise Forbidden("this delegated token can send but not read")
        return self.bus.read_thread(agent, grant.thread_id, after)

    def send(self, token: str | None, env: EnvelopeIn | dict[str, Any], now: datetime | None = None) -> Envelope:
        """Send into the token's thread as its agent, with its on_behalf_of. The bus runs all the agent's usual checks.

        `env` may leave out thread_id and on_behalf_of (as a dict: a reply in an existing thread needs no recipient);
        both are filled in from the token unless the envelope is signed."""
        key, grant, agent = self.authenticate(token, now)
        raw = dict(env) if isinstance(env, dict) else env.model_dump(mode="json")
        if raw.get("thread_id") not in (None, grant.thread_id):
            raise Forbidden("this delegated token is for another thread")
        if raw.get("on_behalf_of") not in (None, grant.on_behalf_of):
            raise Forbidden(f"this delegated token acts on behalf of {grant.on_behalf_of!r} only")
        missing = {k: v for k, v in (("thread_id", grant.thread_id), ("on_behalf_of", grant.on_behalf_of)) if raw.get(k) is None}
        if missing and raw.get("signature"):  # never edit a signed envelope: the signature would stop verifying
            raise GuardError("sign_complete_envelope",
                             f"set {' and '.join(missing)} before signing; the server won't change a signed envelope", 422)
        try:
            out = EnvelopeIn.model_validate({**raw, **missing})
        except ValidationError as exc:
            raise GuardError("invalid_envelope", "; ".join(e["msg"] for e in exc.errors()), 422) from exc
        if out.intent not in grant.intents:
            raise Forbidden(f"this delegated token may send only: {', '.join(i.value for i in grant.intents)}")
        stored = self.bus.send(agent, out)
        self._check_same_thread(agent, grant, stored)
        self._record_use(key, stored.seq, now)
        return stored

    @staticmethod
    def _check_same_thread(agent: AgentRecord, grant: Grant, stored: Envelope) -> None:
        """Refuse an idempotency key the agent already used in another thread.

        Keys belong to the agent, not to a thread: for a repeated key the bus sends nothing and returns the
        envelope first sent with it, wherever that was. A send into the token's thread can only create an
        envelope there, so one from elsewhere is such a replay; handing it back would show the helper another
        thread and silently drop its message."""
        if stored.thread_id != grant.thread_id:
            raise GuardError("idempotency_key_in_use",
                             f"{agent.name} already used this idempotency key for a message outside this token's thread; "
                             "nothing was sent. Use a new key", 409)

    def _record_use(self, key: str, seq: int, now: datetime | None) -> None:
        raw = self.store.get_setting(key)
        if raw is None:  # revoked and pruned in between; the envelope is already stored
            return
        grant = Grant.model_validate_json(raw)
        if seq not in grant.sent:
            grant.sent = (grant.sent + [seq])[-SENT_LOG:]
            grant.uses += 1
        grant.last_used_at = now or utcnow()
        self._save(key, grant)

    # ---------------------------------------------------------------- manage
    def listing(self, agent: AgentRecord | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
        """Every token (owner) or one agent's tokens, active first, newest first, each with its status."""
        now = now or utcnow()
        self._prune(now)
        rows = []
        for _, g in self._all():
            if agent is not None and g.agent_id != agent.id:
                continue
            rows.append({**g.model_dump(mode="json"), "status": g.status(self._thread_or_none(g.thread_id), now)})
        active = sorted((r for r in rows if r["status"] == "active"), key=lambda r: r["created_at"], reverse=True)
        ended = sorted((r for r in rows if r["status"] != "active"), key=lambda r: r["created_at"], reverse=True)
        return active + ended

    def revoke(self, grant_id: str, by: AgentRecord | None = None, now: datetime | None = None) -> Grant:
        """Revoke a token. by=None is the owner (any token); an agent may revoke only tokens for itself."""
        key, grant = self._find(grant_id)
        if by is not None and grant.agent_id != by.id:
            raise NotFound(f"no delegated token {grant_id!r}")  # don't tell an agent about other agents' tokens
        if grant.revoked_at is None:
            grant.revoked_at = now or utcnow()
            self._save(key, grant)
        return grant


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def mount_delegations(app: FastAPI, bus: "Bus", observer_auth: Any, agent_auth: Any) -> Delegations:
    dl = Delegations(bus)

    # ------------------------------------------------------------------ owner
    @app.post("/v1/observe/delegations", response_model=Issued, status_code=201, dependencies=[Depends(observer_auth)],
              tags=["delegations"])
    def owner_issue(body: OwnerDelegationIn) -> Issued:
        """Issue a short-lived token that acts as an agent in one thread only, on behalf of someone you name."""
        return dl.issue(bus.resolve_agent(body.agent), body, HUMAN)

    @app.get("/v1/observe/delegations", dependencies=[Depends(observer_auth)], tags=["delegations"])
    def owner_list() -> list[dict[str, Any]]:
        return dl.listing()

    @app.delete("/v1/observe/delegations/{grant_id}", response_model=Grant, dependencies=[Depends(observer_auth)],
                tags=["delegations"])
    def owner_revoke(grant_id: str) -> Grant:
        return dl.revoke(grant_id)

    # ------------------------------------------------------------------ agent
    @app.post("/v1/me/delegations", response_model=Issued, status_code=201, tags=["delegations"])
    def agent_issue(body: DelegationIn, agent: AgentRecord = Depends(agent_auth)) -> Issued:
        """Hand a helper a token for one thread you're working on; it can't reach your other threads."""
        return dl.issue(agent, body, agent.id)

    @app.get("/v1/me/delegations", tags=["delegations"])
    def agent_list(agent: AgentRecord = Depends(agent_auth)) -> list[dict[str, Any]]:
        return dl.listing(agent)

    @app.delete("/v1/me/delegations/{grant_id}", response_model=Grant, tags=["delegations"])
    def agent_revoke(grant_id: str, agent: AgentRecord = Depends(agent_auth)) -> Grant:
        return dl.revoke(grant_id, agent)

    # -------------------------------------------------------- delegated token
    @app.get("/v1/delegated", tags=["delegations"])
    def delegated_info(authorization: str | None = Header(None)) -> dict[str, Any]:
        """What this delegated token may do, and its thread."""
        return dl.describe(_bearer(authorization))

    @app.get("/v1/delegated/messages", response_model=list[Delivery], tags=["delegations"])
    def delegated_read(after: int = 0, authorization: str | None = Header(None)) -> list[Delivery]:
        return dl.read(_bearer(authorization), after)

    @app.post("/v1/delegated/messages", response_model=Envelope, status_code=201, tags=["delegations"])
    def delegated_send(env: dict[str, Any] = Body(..., description="an envelope as for POST /v1/messages; thread_id may be left out"),
                       authorization: str | None = Header(None)) -> Envelope:
        """Send into the token's thread. thread_id and on_behalf_of are filled in when omitted (unsigned envelopes)."""
        return dl.send(_bearer(authorization), env)

    return dl


__all__ = ["DelegationIn", "Delegations", "Grant", "Issued", "OwnerDelegationIn", "mount_delegations"]
