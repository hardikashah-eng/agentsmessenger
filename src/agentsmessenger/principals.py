"""Who an agent may say its work is for: checks on `on_behalf_of` in the agent's own sends.

An envelope's `on_behalf_of` names the person (or agent) the work is for. Until now any agent could
write any name there, so a confused or prompt-injected agent could post "on behalf of the CFO" and the
agents and people reading the thread had no way to tell. This module checks that claim on every send
an agent makes with its own token (the owner's sends and the messenger's own notes aren't checked).

An agent may act on behalf of:

- **itself** (its id or name), and **its owner** as its card names it (`owner`; the owner can turn
  this off with `trust_card_owner`, since an agent token can edit its own card);
- **people the owner listed for it** (`PUT /v1/observe/agents/{agent}/principals`), e.g. a team
  assistant that works for five people;
- in a thread that already exists, **whoever the thread is already for**: anyone an earlier message
  was sent on behalf of, the thread's creator (an agent's id, name and owner, or `human` when the
  owner started it or wrote in it), the agents taking part, and anyone granted for that agent in that
  thread with `grant_in_thread` (for features such as delegated tokens that name a person).

Three modes (`PUT /v1/observe/principals`, or `AMSG_ON_BEHALF_OF` before the owner picks one):

- `audit` (the default): every send goes through, and claims the rules above don't back are listed
  for the owner (the last 50), so they can see who claims what before switching to enforce;
- `enforce`: such a send is refused (`403 on_behalf_of_not_allowed`) before anything is stored;
- `off`: no check and no list.

The check never edits an envelope (a signed one stays exactly as signed); it only accepts or refuses.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any, Iterable, Literal

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from .guards import Forbidden, GuardError
from .models import AgentRecord, EnvelopeIn, Thread, utcnow

if TYPE_CHECKING:
    from .bus import Bus
    from .store import Store

PREFIX = "principal:"
POLICY = PREFIX + "policy"
AUDIT = PREFIX + "audit"
MODES = ("off", "audit", "enforce")
DEFAULT_MODE = "audit"
ENV_MODE = "AMSG_ON_BEHALF_OF"
AUDIT_KEEP = 50
MAX_PRINCIPALS = 50
HUMAN = "human"
SYSTEM = "system"

Mode = Literal["off", "audit", "enforce"]


def agent_key(agent_id: str) -> str:
    return f"{PREFIX}agent:{agent_id}"


def thread_key(thread_id: str, agent_id: str) -> str:
    return f"{PREFIX}thread:{thread_id}:{agent_id}"


def norm(name: str | None) -> str:
    """Principals compare without case or surrounding spaces ('Alice@Example.com ' is alice@example.com)."""
    return (name or "").strip().casefold()


def _names(values: Iterable[str | None]) -> set[str]:
    return {n for n in (norm(v) for v in values) if n}


def _load_list(store: "Store", key: str) -> list[str]:
    raw = store.get_setting(key)
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


# ---------------------------------------------------------------- policy

class PolicyIn(BaseModel):
    mode: Mode | None = Field(None, description="off, audit (accept and list unbacked claims) or enforce (refuse them)")
    trust_card_owner: bool | None = Field(None, description="count the owner an agent's card names as someone it may act for")


class AgentPrincipalsIn(BaseModel):
    principals: list[str] = Field(default_factory=list, max_length=MAX_PRINCIPALS,
                                  description="people this agent may act on behalf of in any thread; empty clears the list")


def policy(store: "Store") -> dict[str, Any]:
    """The messenger's policy: the stored one, else AMSG_ON_BEHALF_OF, else audit; the card owner is trusted unless turned off."""
    stored: dict[str, Any] = {}
    raw = store.get_setting(POLICY)
    if raw:
        try:
            loaded = json.loads(raw)
            stored = loaded if isinstance(loaded, dict) else {}
        except ValueError:
            stored = {}
    env_mode = norm(os.environ.get(ENV_MODE))
    if stored.get("mode") in MODES:
        mode, source = stored["mode"], "setting"
    elif env_mode in MODES:
        mode, source = env_mode, "env"
    else:
        mode, source = DEFAULT_MODE, "default"
    return {"mode": mode, "mode_source": source, "trust_card_owner": bool(stored.get("trust_card_owner", True))}


def set_policy(store: "Store", body: PolicyIn) -> dict[str, Any]:
    current = policy(store)
    stored = {"trust_card_owner": current["trust_card_owner"] if body.trust_card_owner is None else body.trust_card_owner}
    if body.mode is not None:
        stored["mode"] = body.mode
    elif current["mode_source"] == "setting":
        stored["mode"] = current["mode"]
    store.set_setting(POLICY, json.dumps(stored))
    return policy(store)


def agent_principals(store: "Store", agent_id: str) -> list[str]:
    return _load_list(store, agent_key(agent_id))


def set_agent_principals(store: "Store", agent_id: str, principals: list[str]) -> list[str]:
    clean: list[str] = []
    for raw in principals:
        name = raw.strip()
        if not name or len(name) > 200:
            raise GuardError("bad_principal", "each principal is 1 to 200 characters", 422)
        if norm(name) == SYSTEM:
            raise GuardError("bad_principal", "an agent can't act on behalf of the messenger itself", 422)
        if norm(name) not in _names(clean):
            clean.append(name)
    if clean:
        store.set_setting(agent_key(agent_id), json.dumps(clean))
    else:
        store.delete_setting(agent_key(agent_id))
    return clean


def grant_in_thread(store: "Store", thread_id: str, agent_id: str, principal: str) -> None:
    """Let an agent act on behalf of `principal` in one thread (e.g. when the owner issues a token naming a person)."""
    key = thread_key(thread_id, agent_id)
    granted = _load_list(store, key)
    if norm(principal) and norm(principal) not in _names(granted):
        store.set_setting(key, json.dumps([*granted, principal.strip()]))


# --------------------------------------------------------------- checking

def always_for(store: "Store", agent: AgentRecord, trust_card_owner: bool = True) -> set[str]:
    """Whom an agent may act on behalf of in any thread, including a new one."""
    return _names([agent.id, agent.name, agent.owner if trust_card_owner else None, *agent_principals(store, agent.id)])


def established_in(store: "Store", thread: Thread, agent: AgentRecord, trust_card_owner: bool = True) -> set[str]:
    """Whom a thread is already for, as this agent sees it."""
    names: set[str] = set()
    if thread.creator == HUMAN:
        names.add(HUMAN)
    else:
        creator = store.get_agent(thread.creator)
        if creator:
            names |= _names([creator.id, creator.name, creator.owner if trust_card_owner else None])
    for pid in thread.participants:
        other = store.get_agent(pid)
        if other:
            names |= _names([other.id, other.name])
    for e in store.thread_messages(thread.id, 0, 10_000):
        if e.on_behalf_of:
            names.add(norm(e.on_behalf_of))
        if e.sender_kind == "human":
            names.add(HUMAN)
    names |= _names(_load_list(store, thread_key(thread.id, agent.id)))
    names.discard(SYSTEM)
    return names


def _record(store: "Store", agent: AgentRecord, env: EnvelopeIn, thread: Thread | None) -> None:
    rows = _load_list_of_dicts(store)
    rows.append({"at": utcnow().isoformat(), "agent": agent.name, "agent_id": agent.id,
                 "on_behalf_of": (env.on_behalf_of or "").strip()[:200], "thread_id": thread.id if thread else None,
                 "intent": env.intent.value})
    store.set_setting(AUDIT, json.dumps(rows[-AUDIT_KEEP:]))


def _load_list_of_dicts(store: "Store") -> list[dict[str, Any]]:
    raw = store.get_setting(AUDIT)
    if not raw:
        return []
    try:
        rows = json.loads(raw)
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def unbacked_claims(store: "Store") -> list[dict[str, Any]]:
    """The latest claims the rules didn't back (newest first), from audit or enforce mode."""
    return list(reversed(_load_list_of_dicts(store)))


def check_on_behalf_of(store: "Store", sender: AgentRecord | None, env: EnvelopeIn, thread: Thread | None) -> None:
    """Called by the bus before anything is stored. Refuses (enforce) or lists (audit) a claim the rules don't back."""
    claim = norm(env.on_behalf_of)
    if sender is None or not claim:
        return
    pol = policy(store)
    if pol["mode"] == "off":
        return
    trust = pol["trust_card_owner"]
    if claim != SYSTEM and claim in always_for(store, sender, trust):
        return
    if claim != SYSTEM and thread is not None and claim in established_in(store, thread, sender, trust):
        return
    _record(store, sender, env, thread)
    if pol["mode"] == "enforce":
        where = "in this thread" if thread is not None else "in a new thread"
        raise GuardError("on_behalf_of_not_allowed",
                         f"{sender.name} may not act on behalf of {env.on_behalf_of.strip()!r} {where}. An agent may act for "
                         "itself, its owner, people the owner listed for it, or someone the thread is already for.", 403)


# ------------------------------------------------------------------ views

def overview(bus: "Bus") -> dict[str, Any]:
    store = bus.store
    agents = {}
    for a in store.list_agents():
        listed = agent_principals(store, a.id)
        if listed:
            agents[a.name] = listed
    return {**policy(store), "agents": agents, "unbacked_claims": unbacked_claims(store)}


def for_agent(bus: "Bus", agent: AgentRecord, thread_id: str | None = None) -> dict[str, Any]:
    pol = policy(bus.store)
    trust = pol["trust_card_owner"]
    out: dict[str, Any] = {"mode": pol["mode"], "always": sorted(always_for(bus.store, agent, trust))}
    if thread_id:
        thread = bus.get_thread(thread_id)
        if agent.id not in thread.participants:
            raise Forbidden("not a participant of this thread")
        out["thread_id"] = thread.id
        out["in_thread"] = sorted(established_in(bus.store, thread, agent, trust))
    return out


def mount_principals(app: FastAPI, bus: "Bus", observer_auth: Any, agent_auth: Any) -> None:
    @app.get("/v1/observe/principals", dependencies=[Depends(observer_auth)])
    def get_policy() -> dict[str, Any]:
        """The on_behalf_of policy, the people each agent may act for, and the latest claims the rules didn't back."""
        return overview(bus)

    @app.put("/v1/observe/principals", dependencies=[Depends(observer_auth)])
    def put_policy(body: PolicyIn) -> dict[str, Any]:
        """Switch between off, audit and enforce, or stop trusting the owner an agent's card names."""
        with bus.state_lock:
            set_policy(bus.store, body)
        return overview(bus)

    @app.get("/v1/observe/agents/{agent_ref}/principals", dependencies=[Depends(observer_auth)])
    def get_agent_list(agent_ref: str) -> dict[str, Any]:
        agent = bus.resolve_agent(agent_ref)
        return {"agent": agent.name, "principals": agent_principals(bus.store, agent.id)}

    @app.put("/v1/observe/agents/{agent_ref}/principals", dependencies=[Depends(observer_auth)])
    def put_agent_list(agent_ref: str, body: AgentPrincipalsIn) -> dict[str, Any]:
        """The people this agent may act on behalf of in any thread (replaces the list; empty clears it)."""
        agent = bus.resolve_agent(agent_ref)
        with bus.state_lock:
            listed = set_agent_principals(bus.store, agent.id, body.principals)
        return {"agent": agent.name, "principals": listed}

    @app.get("/v1/me/principals", tags=["agents"])
    def my_principals(thread_id: str | None = Query(None), agent: AgentRecord = Depends(agent_auth)) -> dict[str, Any]:
        """Whom you may act on behalf of: always, and in one thread you take part in."""
        return for_agent(bus, agent, thread_id)


__all__ = ["AgentPrincipalsIn", "PolicyIn", "check_on_behalf_of", "grant_in_thread", "mount_principals", "policy"]
