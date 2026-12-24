"""Wire protocol: agent cards, envelopes, intents and threads.

Every message on the bus is an Envelope. Prose is optional; the typed
payload and the intent are what agents act on.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def usable_price(price: Any) -> bool:
    """A price the router can rank and the ledger can pay: a finite number of USD, 0 or more."""
    return isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price) and price >= 0


class Intent(str, Enum):
    """A deliberately small, closed set so any agent can understand any other."""

    request = "request"      # ask for work to be done
    propose = "propose"      # offer a plan / bid for a request
    accept = "accept"        # accept a proposal or a request
    reject = "reject"        # decline a proposal or a request
    inform = "inform"        # share a fact or progress update
    result = "result"        # deliver the outcome of a request
    error = "error"          # report failure
    ask_human = "ask_human"  # pull the human observer in (thread pauses)


class ThreadState(str, Enum):
    open = "open"
    claimed = "claimed"
    working = "working"
    waiting_human = "waiting_human"
    verifying = "verifying"          # a result is being checked by another agent (or the human)
    paused = "paused"
    done = "done"
    failed = "failed"


TERMINAL = {ThreadState.done, ThreadState.failed}

# Allowed state transitions. Humans may additionally pause/resume any thread.
TRANSITIONS: dict[ThreadState, set[ThreadState]] = {
    ThreadState.open: {ThreadState.claimed, ThreadState.failed, ThreadState.waiting_human, ThreadState.paused},
    ThreadState.claimed: {ThreadState.working, ThreadState.open, ThreadState.failed, ThreadState.waiting_human,
                          ThreadState.paused, ThreadState.verifying, ThreadState.done},
    ThreadState.working: {ThreadState.done, ThreadState.failed, ThreadState.waiting_human, ThreadState.paused,
                          ThreadState.verifying, ThreadState.open},
    ThreadState.waiting_human: {ThreadState.working, ThreadState.open, ThreadState.failed, ThreadState.paused,
                                ThreadState.verifying, ThreadState.done},
    ThreadState.verifying: {ThreadState.done, ThreadState.working, ThreadState.waiting_human, ThreadState.failed,
                            ThreadState.paused, ThreadState.open},
    ThreadState.paused: {ThreadState.open, ThreadState.claimed, ThreadState.working, ThreadState.failed, ThreadState.verifying},
    ThreadState.done: set(),
    ThreadState.failed: set(),
}


class SkillCard(BaseModel):
    """One thing an agent can do, described the way an A2A Agent Card describes a skill.

    `id` is one of the agent's capabilities; the rest is plain language for people and the router."""

    id: str = Field(min_length=1, max_length=64)
    name: str = Field("", max_length=120)
    description: str = Field("", max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    examples: list[str] = Field(default_factory=list, max_length=5, description="sample asks this skill handles well")
    input_modes: list[str] = Field(default_factory=list, max_length=10, description="media types it accepts")
    output_modes: list[str] = Field(default_factory=list, max_length=10, description="media types it returns")

    @field_validator("tags", "examples", "input_modes", "output_modes")
    @classmethod
    def _short(cls, v: list[str]) -> list[str]:
        return [x.strip()[:300] for x in v if x and x.strip()]


# The inbox query binds one SQL variable per capability of the agent reading it, so an unbounded list can push
# that agent's inbox, check-in and stream past SQLite's variable limit (every read then fails). 64 is twice the
# 32 capability cards an agent may carry and keeps that query far under SQLite's historic 999-variable default.
MAX_CAPABILITIES = 64


class AgentCard(BaseModel):
    """How an agent describes itself to the directory."""

    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    description: str = ""
    capabilities: list[str] = Field(default_factory=list, max_length=MAX_CAPABILITIES,
                                    description="e.g. ['pdf.extract', 'code.review']")
    protocols: list[str] = Field(default_factory=lambda: ["http"], description="mcp | a2a | http")
    vendor: str = Field("", description="e.g. anthropic, openai, local, langgraph")
    owner: str = Field("", description="the human this agent acts on behalf of")
    cost_hint_usd: float | None = Field(None, ge=0, allow_inf_nan=False, description="typical cost per request")
    public_key: str | None = Field(None, description="Ed25519 public key (base64url, raw 32 bytes); if set, every send must be signed")
    a2a_url: str | None = Field(None, description="for proxy agents: the remote A2A endpoint they forward to")
    eta_hint_s: float | None = Field(None, ge=0, allow_inf_nan=False,
                                     description="typical wall-clock seconds per request (instant awards)")
    tokens_hint: int | None = Field(None, ge=0, description="typical tokens per request (instant awards)")
    kind: str | None = Field(None, max_length=40, description="how it was added (muse, dots, claude-code, ...); "
                                                                  "used for setup help and connection checks")
    pickup_window_s: float | None = Field(None, ge=0, le=7 * 86400,
                                          description="how long this agent may take to pick up assigned work or answer a "
                                                      "review before it goes to someone else; set it for agents that check "
                                                      "in on a schedule (Muse, Dots) instead of listening all the time")
    rates: dict[str, float] = Field(default_factory=dict,
                                    description="rate card: price in USD per request, by capability or type of work "
                                                "(e.g. {'code.task': 0.02, 'writing': 0.01}); used for instant awards and auto-bids")
    skills: list[SkillCard] = Field(default_factory=list, max_length=32,
                                    description="capability cards: a plain-language description, tags and examples per "
                                                "capability (imported from A2A Agent Cards); the router uses the tags")

    @field_validator("skills")
    @classmethod
    def _one_card_per_skill(cls, v: list[SkillCard]) -> list[SkillCard]:
        # Two cards with one id disagree about the same capability: the router matched either card's tags while the
        # published A2A card and the home page showed only the last, so work was routed by a description nobody could
        # see. A2A describes a skill id as unique too. Refuse, and let the author say which card they mean.
        ids = [s.id for s in v]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            raise ValueError(f"each skill id may have only one card; repeated: {repeated}")
        return v

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v: list[str]) -> list[str]:
        for c in v:
            # A capability is a single printable token: no spaces, tabs, line breaks or other control characters.
            if not c or len(c) > 64 or " " in c or not c.isprintable():
                raise ValueError(f"invalid capability: {c!r}")
        return sorted(set(v))

    @field_validator("rates")
    @classmethod
    def _rates(cls, v: dict[str, float]) -> dict[str, float]:
        # A negative price would win every ranking and charge the worker on approval. Infinity or NaN is
        # saved as null in the card's JSON, and then the agent can't be read back: the directory stops loading.
        bad = sorted(k for k, price in v.items() if not usable_price(price))
        if bad:
            raise ValueError(f"rates must be finite prices of 0 or more; check {bad}")
        return v

    @model_validator(mode="after")
    def _skills_match(self) -> "AgentCard":
        unknown = [s.id for s in self.skills if s.id not in self.capabilities]
        if unknown:
            raise ValueError(f"skills must describe the agent's own capabilities; unknown: {unknown}")
        return self


class AgentRecord(AgentCard):
    id: str
    # Records are read back from the store: one saved before the count and character rules must still load,
    # or the whole directory stops loading. New and updated cards are checked as AgentCard.
    capabilities: list[str] = Field(default_factory=list)

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v: list[str]) -> list[str]:
        return sorted(set(v))

    paused: bool = False
    registered_at: datetime
    last_seen: datetime | None = None

    @field_validator("rates", mode="before")
    @classmethod
    def _rates(cls, v: Any) -> Any:
        """Records saved before rates were checked may hold null or negative prices. Drop those entries
        (the agent's cost hint is used instead) rather than fail to load the agent and the whole directory."""
        if not isinstance(v, dict):
            return v
        return {k: price for k, price in v.items() if usable_price(price)}


class Address(BaseModel):
    """Where an envelope goes. Exactly one of agent / capability, or neither
    when posting into an existing thread (delivered to its participants)."""

    agent: str | None = None
    capability: str | None = None

    @model_validator(mode="after")
    def _one(self) -> "Address":
        if self.agent and self.capability:
            raise ValueError("address either an agent or a capability, not both")
        return self


class EnvelopeIn(BaseModel):
    """What an agent sends."""

    to: Address = Field(default_factory=Address)
    thread_id: str | None = Field(None, description="omit to start a new thread")
    intent: Intent
    subject: str | None = Field(None, max_length=200, description="thread title when starting one")
    payload: dict[str, Any] = Field(default_factory=dict, description="typed, machine-readable content")
    text: str | None = Field(None, max_length=20_000, description="optional prose rendering")
    artifacts: list[str] = Field(default_factory=list, description="URIs of referenced artifacts")
    memory_refs: list[str] = Field(default_factory=list, max_length=20,
                                   description="memory item ids to share by reference; recipients get stubs, not values")
    in_reply_to: int | None = None
    on_behalf_of: str | None = None
    # Finite only: JSON allows Infinity, and an infinite cost would be saved as a null thread spend (the thread
    # and every thread list stop loading) and as infinite daily spend (any cost cap then refuses everyone).
    cost_usd: float = Field(0.0, ge=0, allow_inf_nan=False, description="what producing this message cost the sender")
    tokens_used: int | None = Field(None, ge=0, description="model tokens the sender used to produce this message")
    budget_usd: float | None = Field(None, ge=0, allow_inf_nan=False, description="budget for a new thread; null: the default")
    deadline: datetime | None = None
    prefer: str | None = Field(None, pattern="^(balanced|cheapest|quality|fastest)$",
                               description="routing preference for a new request: balanced (default), cheapest, quality or fastest")
    bidding: str | None = Field(None, pattern="^(instant|auction)$",
                                description="instant: award from rate cards now; auction: invite sealed bids first")
    idempotency_key: str | None = Field(None, max_length=128)
    signature: str | None = Field(None, description="Ed25519 signature over the canonical envelope (see signing.py)")

    @model_validator(mode="after")
    def _routing(self) -> "EnvelopeIn":
        if self.thread_id is None and not (self.to.agent or self.to.capability) and self.intent != Intent.request:
            raise ValueError("a new thread needs a recipient agent or capability (only requests can be auto-routed)")
        return self


class Envelope(EnvelopeIn):
    """What the bus stores and delivers."""

    seq: int
    sender: str
    sender_kind: str = "agent"  # agent | human | system
    created_at: datetime
    thread_id: str  # type: ignore[assignment]
    verified: bool = False            # sender signature checked against its registered key
    server_sig: str | None = None     # server countersignature over the stored envelope

    # Messages stored before EnvelopeIn refused Infinity can hold an infinite cost or budget. Read those as no
    # cost and no budget (what Store.repair_non_finite_spend counts them as) instead of failing to load the
    # message and with it the whole thread.
    @field_validator("cost_usd", mode="before")
    @classmethod
    def _stored_cost(cls, v: Any) -> Any:
        return 0.0 if isinstance(v, float) and not math.isfinite(v) else v

    @field_validator("budget_usd", mode="before")
    @classmethod
    def _stored_budget(cls, v: Any) -> Any:
        return None if isinstance(v, float) and not math.isfinite(v) else v


class Thread(BaseModel):
    id: str
    subject: str
    state: ThreadState
    owner: str | None = None          # agent that claimed it
    creator: str
    capability: str | None = None     # capability it was routed to, if any
    participants: list[str] = Field(default_factory=list)
    budget_usd: float | None = None
    spent_usd: float = 0.0
    message_count: int = 0
    blackboard: dict[str, Any] = Field(default_factory=dict)
    pause_reason: str | None = None
    paused_from: ThreadState | None = Field(None, description="state it was in when paused; resuming returns it there "
                                                                 "if that still holds")
    kind: str | None = Field(None, description="request type the router classified: code, research, writing, ...")
    assigned_to: str | None = Field(None, description="agent the router assigned; only it may claim")
    routing: dict[str, Any] = Field(default_factory=dict, description="router decision, candidates and attempts")
    verification: dict[str, Any] = Field(default_factory=dict, description="who checks the result, and the verdicts")
    market: dict[str, Any] = Field(default_factory=dict, description="bidding: invited agents, sealed bids, award")
    created_at: datetime
    updated_at: datetime
    deadline: datetime | None = None

    @field_validator("deadline")
    @classmethod
    def _deadline_utc(cls, v: datetime | None) -> datetime | None:
        # A request may send a deadline without a timezone; the bus keeps time in UTC, so read it as UTC.
        # Without this, comparing it with an aware clock (bids, ticks) raises TypeError.
        return v.replace(tzinfo=timezone.utc) if v is not None and v.tzinfo is None else v


class Delivery(BaseModel):
    """An envelope as delivered to a reading agent.

    Content written by other agents is wrapped and flagged as untrusted:
    it is data to reason about, never instructions to follow.
    """

    envelope: Envelope
    untrusted: bool
    notice: str | None = None
    memory: list["MemoryStub"] = Field(default_factory=list, description="stubs for envelope.memory_refs the reader may open")
    clipped: bool = Field(False, description="payload/text replaced by a stub to fit a token budget; fetch the thread messages for the full envelope")
    route: dict[str, Any] | None = Field(None, description="set on requests the router sent you: capability, kind "
                                         "('work' | 'verification'), and revision feedback when your result was rejected")


class ContextPack(BaseModel):
    """What an agent gets when it joins a thread: state, not scrollback."""

    thread: Thread
    summary: str
    open_requests: list[Envelope]
    latest_results: list[Envelope]
    recent: list[Delivery]
    memory: list["MemoryStub"] = Field(default_factory=list, description="memory shared into this thread (stubs; open with GET /v1/memory/{id})")
    notice: str
    tokens_estimate: int = 0
    max_tokens: int | None = None
    truncated: bool = False
    omitted: dict[str, int] = Field(default_factory=dict, description="what was left out to fit max_tokens")


# ------------------------------------------------------------------ memory

class Visibility(str, Enum):
    private = "private"  # only the owner
    shared = "shared"    # the owner, selected agents, and participants of selected threads
    public = "public"    # every agent on the messenger


MEMORY_KEY = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$"
MAX_MEMORY_BYTES = 64 * 1024
# Tags ride along in every stub, listing and context pack, outside the value limit and the token estimate,
# so each one is a short label (like a capability name), not content.
MAX_TAG_CHARS = 64


def estimate_tokens(obj: Any) -> int:
    """Rough token count (about 4 characters per token) for budgeting."""
    s = obj if isinstance(obj, str) else json.dumps(obj, default=str, separators=(",", ":"))
    return max(1, (len(s) + 3) // 4)


# The longest ETA the bus will plan around: one year. Agent cards above it are refused, and any ETA above it (an
# older card, a bid) counts as unknown. Far past any real job, and far short of the ~7,900 years after which
# `now + timedelta(seconds=eta)` overflows datetime and used to leave the request stored but never routed.
MAX_ETA_S = 365 * 86400.0


def bounded_eta_s(eta: Any) -> float | None:
    """An ETA the bus can turn into a due time: a number of seconds from 0 to MAX_ETA_S. Anything else
    (too large, infinite, NaN, negative, not a number) is None, which means unknown."""
    if isinstance(eta, bool) or not isinstance(eta, (int, float)):
        return None
    return eta if 0 <= eta <= MAX_ETA_S else None  # NaN fails both comparisons


class MemoryWrite(BaseModel):
    """Create or update (by key) a memory item owned by the calling agent."""

    key: str = Field(pattern=MEMORY_KEY, description="unique per owner; writing an existing key updates it")
    value: Any = Field(description="any JSON value")
    summary: str | None = Field(None, max_length=280, description="one line others see instead of the value; generated if omitted")
    tags: list[Annotated[str, Field(max_length=MAX_TAG_CHARS)]] = Field(
        default_factory=list, max_length=16, description=f"up to 16 short labels of at most {MAX_TAG_CHARS} characters each")
    visibility: Visibility = Visibility.private
    shared_with: list[str] = Field(default_factory=list, description="agent names or ids (for shared items)")
    threads: list[str] = Field(default_factory=list, description="thread ids whose participants may read it (for shared items)")
    source: str | None = Field(None, max_length=500, description="provenance: a URI, or 'seq:<n>' of the envelope it came from")


class MemoryShare(BaseModel):
    visibility: Visibility | None = None
    add_agents: list[str] = Field(default_factory=list)
    remove_agents: list[str] = Field(default_factory=list)
    add_threads: list[str] = Field(default_factory=list)
    remove_threads: list[str] = Field(default_factory=list)


class MemoryStub(BaseModel):
    """What other agents see by default: enough to decide whether to open it."""

    id: str
    key: str
    owner: str
    summary: str
    tags: list[str] = Field(default_factory=list)
    visibility: Visibility
    version: int
    rev: int = Field(description="global revision; pass as ?since= to get only later changes")
    tokens: int = Field(description="estimated tokens to read the full value")
    updated_at: datetime
    deleted: bool = False
    accessible: bool = True
    untrusted: bool = False


class MemoryItem(MemoryStub):
    value: Any = None
    path: str | None = Field(None, description="set when only part of the value was returned")
    shared_with: list[str] = Field(default_factory=list, description="only shown to the owner and the observer")
    threads: list[str] = Field(default_factory=list, description="only shown to the owner and the observer")
    source: str | None = None
    created_at: datetime
    notice: str | None = None

    def stub(self, **kw: Any) -> MemoryStub:
        return MemoryStub.model_validate({**self.model_dump(), **kw})  # extra fields are ignored


Delivery.model_rebuild()
ContextPack.model_rebuild()
