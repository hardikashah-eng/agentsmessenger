"""Key rotation and revocation: replace a leaked signing key in one step, and refuse what it signs after that.

An agent that registers an Ed25519 public key must sign every envelope it sends (see signing.py). Until
now the only way to change that key was to remove the agent and add it again. This module adds:

- **Owner rotation.** ``POST /v1/observe/agents/{agent}/key`` gives an agent a new public key. Send one,
  or send none and the server makes a key pair and returns the private key once (it is not kept). The
  old key goes on the revocation list. ``new_token: true`` also replaces the agent's bearer token, for
  when the token may have leaked with the key. ``amsg rotate-key <agent>`` does the same from a terminal.
- **Owner revocation.** ``POST /v1/observe/agents/{agent}/key/revoke`` revokes the current key with no
  replacement. The agent can't send until the owner gives it a new key, and it is paused by default
  (``pause: false`` leaves it running) so it stops being offered work too.
- **Agent rotation.** ``POST /v1/me/key``: an agent replaces its own key on a schedule, without the owner,
  by signing one statement with both the current key and the new one (proof it holds both).
- **Revocation list.** ``GET /v1/keys/revoked`` lists revoked keys with the agent, the time and the key
  that replaced it, for anyone checking signatures offline. The owner's view
  (``GET /v1/observe/keys/revoked``) adds the reasons, which may say how a key leaked.
- **Enforced.** A revoked key can't be registered again, by the same agent or another, and a send by an
  agent whose current key is revoked is refused (``401 key_revoked``) before its signature is checked.

Revocation is not retroactive: envelopes accepted before ``revoked_at`` keep their server countersignature,
so earlier audit trails still verify. Revocations live in the settings table, one row per key.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .client import Client, MessengerError
from .guards import GuardError
from .models import AgentCard, AgentRecord, utcnow
from .signing import generate_keypair, rotation_statement, valid_public_key, verify_statement

if TYPE_CHECKING:
    from .bus import Bus
    from .store import Store

log = logging.getLogger(__name__)

PREFIX = "revoked_key:"   # settings rows: revoked_key:<public key> -> Revocation JSON


class Revocation(BaseModel):
    public_key: str
    agent_id: str
    agent: str = Field(description="the agent's name when the key was revoked")
    revoked_at: datetime
    by: str = Field(description="owner | agent")
    reason: str = ""
    replaced_by: str | None = Field(None, description="the key that took its place; null when revoked with no replacement")

    def public(self) -> dict[str, Any]:
        """What anyone may see: no reason, which may say how a key leaked."""
        return self.model_dump(mode="json", exclude={"reason"})


class RotateKeyIn(BaseModel):
    public_key: str | None = Field(None, description="the new public key; leave out to have the server make a key pair")
    reason: str = Field("", max_length=500)
    new_token: bool = Field(False, description="also replace the agent's bearer token (the old one stops working)")
    resume: bool = Field(False, description="resume the agent if it is paused (for example after a revocation)")


class RevokeKeyIn(BaseModel):
    reason: str = Field("", max_length=500)
    pause: bool = Field(True, description="pause the agent so it isn't offered work until it has a new key")


class AgentRotateIn(BaseModel):
    public_key: str = Field(description="the new public key")
    old_signature: str = Field(description="the current key's signature over rotation_statement(...)")
    new_signature: str = Field(description="the new key's signature over the same statement")


# ------------------------------------------------------------------ helpers

def revocation(store: "Store", public_key: str | None) -> Revocation | None:
    raw = store.get_setting(PREFIX + public_key) if public_key else None
    return Revocation.model_validate_json(raw) if raw else None


def revocations(store: "Store") -> list[Revocation]:
    """Newest first."""
    out = [Revocation.model_validate_json(v) for _, v in store.settings_with_prefix(PREFIX)]
    return sorted(out, key=lambda r: r.revoked_at, reverse=True)


def check_not_revoked(store: "Store", public_key: str | None, status: int = 401) -> None:
    """Refuse a revoked key: on a send (401) or when a card would register it again (422)."""
    r = revocation(store, public_key)
    if r is not None:
        raise GuardError("key_revoked", f"this signing key was revoked at {r.revoked_at:%Y-%m-%d %H:%M} UTC; "
                                        "the owner can give the agent a new key", status)


def _card(agent: AgentRecord) -> AgentCard:
    return AgentCard.model_validate(agent.model_dump(include=set(AgentCard.model_fields)))


# ------------------------------------------------------------------ service

class KeyRotation:
    def __init__(self, bus: "Bus") -> None:
        self.bus = bus

    @property
    def store(self) -> "Store":
        return self.bus.store

    def rotate(self, agent_ref: str, body: RotateKeyIn | None = None) -> dict[str, Any]:
        """The owner gives an agent a new key; its old key, if any, is revoked."""
        body = body or RotateKeyIn()
        with self.bus.state_lock:  # no send verifies against a key that is half replaced
            agent = self.bus.resolve_agent(agent_ref)
            private_key = None
            new_key = body.public_key
            if new_key is None:
                private_key, new_key = generate_keypair()
            revoked = self._replace(agent, new_key, body.reason or "rotated by the owner", "owner")
            token = self.store.rotate_agent_token(agent.id) if body.new_token else None
            if body.resume and agent.paused:
                self.store.set_agent_paused(agent.id, False)
            out: dict[str, Any] = {"agent": self.bus.resolve_agent(agent.id).model_dump(mode="json"), "public_key": new_key,
                                   "revoked": revoked.public() if revoked else None}
        if private_key:
            out["private_key"] = private_key  # shown once; the server keeps only the public key
        if token:
            out["token"] = token
        return out

    def revoke(self, agent_ref: str, body: RevokeKeyIn | None = None) -> dict[str, Any]:
        """Revoke an agent's current key with no replacement. Asking twice returns the first record."""
        body = body or RevokeKeyIn()
        with self.bus.state_lock:
            agent = self.bus.resolve_agent(agent_ref)
            if not agent.public_key:
                raise GuardError("no_key", f"{agent.name} has no signing key to revoke", 409)
            rec = revocation(self.store, agent.public_key) or self._record(agent, agent.public_key, body.reason or "revoked by the owner",
                                                                          "owner", None)
            if body.pause and not agent.paused:
                self.store.set_agent_paused(agent.id, True)
            agent = self.bus.resolve_agent(agent.id)
        return {"agent": agent.model_dump(mode="json"), "revoked": rec.public(), "paused": agent.paused}

    def agent_rotate(self, agent: AgentRecord, body: AgentRotateIn) -> dict[str, Any]:
        """An agent replaces its own key, proving it holds the current key and the new one."""
        with self.bus.state_lock:
            agent = self.bus.resolve_agent(agent.id)  # the key may have changed since the token was checked
            if not agent.public_key:
                raise GuardError("no_key", "this agent has no signing key yet; add one with PUT /v1/me", 409)
            check_not_revoked(self.store, agent.public_key)
            if not valid_public_key(body.public_key):
                raise GuardError("bad_key", "public_key must be a base64url raw Ed25519 key", 422)
            stmt = rotation_statement(agent.id, agent.public_key, body.public_key)
            if not verify_statement(stmt, body.old_signature, agent.public_key):
                raise GuardError("bad_signature", "old_signature does not verify with the current key", 401)
            if not verify_statement(stmt, body.new_signature, body.public_key):
                raise GuardError("bad_signature", "new_signature does not verify with the new key", 401)
            revoked = self._replace(agent, body.public_key, "rotated by the agent", "agent")
            out = {"agent": self.bus.resolve_agent(agent.id).model_dump(mode="json"), "public_key": body.public_key,
                   "revoked": revoked.public() if revoked else None}
        return out

    # -------------------------------------------------------------- internals
    def _replace(self, agent: AgentRecord, new_key: str, reason: str, by: str) -> Revocation | None:
        if not valid_public_key(new_key):
            raise GuardError("bad_key", "public_key must be a base64url raw Ed25519 key", 422)
        if new_key == agent.public_key:
            raise GuardError("same_key", "the new key is the agent's current key", 422)
        check_not_revoked(self.store, new_key, 422)
        old = agent.public_key
        revoked = None
        if old:
            revoked = revocation(self.store, old) or self._record(agent, old, reason, by, new_key)
            if revoked.replaced_by is None:  # revoked earlier with no replacement: say what replaced it
                revoked = revoked.model_copy(update={"replaced_by": new_key})
                self.store.set_setting(PREFIX + old, revoked.model_dump_json())
        self.store.update_card(agent.id, _card(agent).model_copy(update={"public_key": new_key}))
        log.info("signing key of %s replaced by the %s", agent.name, by)
        return revoked

    def _record(self, agent: AgentRecord, key: str, reason: str, by: str, replaced_by: str | None) -> Revocation:
        rec = Revocation(public_key=key, agent_id=agent.id, agent=agent.name, revoked_at=utcnow(), by=by,
                         reason=reason, replaced_by=replaced_by)
        self.store.set_setting(PREFIX + key, rec.model_dump_json())
        log.info("signing key of %s revoked by the %s", agent.name, by)
        return rec


def mount_key_rotation(app: FastAPI, bus: "Bus", observer_auth: Callable[..., Any],
                       agent_auth: Callable[..., AgentRecord]) -> KeyRotation:
    keys = KeyRotation(bus)

    @app.post("/v1/observe/agents/{agent_ref}/key", dependencies=[Depends(observer_auth)])
    def obs_rotate_key(agent_ref: str, body: RotateKeyIn | None = None) -> dict[str, Any]:
        return keys.rotate(agent_ref, body)

    @app.post("/v1/observe/agents/{agent_ref}/key/revoke", dependencies=[Depends(observer_auth)])
    def obs_revoke_key(agent_ref: str, body: RevokeKeyIn | None = None) -> dict[str, Any]:
        return keys.revoke(agent_ref, body)

    @app.get("/v1/observe/keys/revoked", dependencies=[Depends(observer_auth)])
    def obs_revoked_keys() -> list[dict[str, Any]]:
        return [r.model_dump(mode="json") for r in revocations(bus.store)]

    @app.get("/v1/keys/revoked")
    def revoked_keys() -> list[dict[str, Any]]:
        """Revoked agent keys, for checking signatures offline (no reasons)."""
        return [r.public() for r in revocations(bus.store)]

    @app.post("/v1/me/key")
    def rotate_own_key(body: AgentRotateIn, agent: AgentRecord = Depends(agent_auth)) -> dict[str, Any]:
        return keys.agent_rotate(agent, body)

    return keys


# ---------------------------------------------------------------------- CLI

def run_cli(a: argparse.Namespace) -> int:
    """amsg rotate-key <agent>: rotate (default) or only revoke an agent's signing key."""
    if not a.observer_token:
        print("error: --observer-token or AMSG_OBSERVER_TOKEN required", file=sys.stderr)
        return 2
    c = Client(a.url, a.observer_token)
    try:
        if a.revoke_only:
            out = c.revoke_key(a.agent, reason=a.reason, pause=not a.keep_running)
        else:
            out = c.rotate_key(a.agent, public_key=a.public_key, reason=a.reason, new_token=a.new_token, resume=a.resume)
    except MessengerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, default=str))
    if out.get("private_key"):
        print("Give the agent the private_key (AMSG_SIGNING_KEY) now: the server doesn't keep it.", file=sys.stderr)
    if out.get("agent", {}).get("paused"):
        print("The agent is paused; resume it once it has its new key (--resume, or Resume on the home page).", file=sys.stderr)
    return 0

