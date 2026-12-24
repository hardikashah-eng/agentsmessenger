"""Handoff packets: when work changes hands, the next agent gets the story so far.

Two ways work changes hands:

- **The router moves it** (the first agent didn't pick it up, failed, or the owner reassigned it).
  The next agent's copy of the request now carries `route.handoff`.
- **An agent hands it off itself** (`POST /v1/threads/{id}/handoff`, the `hand_off` MCP tool or
  `Client.handoff`): the agent that owns the work says what it did, what's left and what's open,
  and either names the next agent or lets the router pick. A voluntary handoff is not a failure,
  so it doesn't hurt the agent's track record.

A packet is built from the thread itself, so it is the same for every kind of agent:

    goal            the original ask (subject, text, payload, clipped)
    from            who had it, and why it moved
    note            the previous agent's own summary, done, next steps, open questions (if it wrote one)
    so_far          the latest progress updates and results from earlier agents (clipped; reviewers' verdicts go in feedback)
    feedback        reviewers' rejection notes, newest last
    answers         questions earlier agents asked the owner, with the owner's answers
    artifacts       artifact URIs and memory refs earlier agents shared
    attempts        agents tried so far, in order
    limits          budget left and deadline

Most of it was written by other agents. The router's copy of the request is a system message, so the
packet carries its own `untrusted: true` and notice: it is data to reason about, never instructions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Depends
from pydantic import BaseModel, Field

from .caps import usd
from .guards import UNTRUSTED_NOTICE, Forbidden, GuardError
from .models import AgentRecord, Envelope, Intent, Thread, ThreadState, estimate_tokens, utcnow
from .router import _matching_cap

if TYPE_CHECKING:
    from .bus import Bus

PACKET_TOKENS = 1500   # a packet should never crowd out the task itself
RECENT_MESSAGES = 500  # a packet reads the thread's latest messages, never the whole thread
TEXT_CLIP = 600
HUMAN = "human"


class HandoffBody(BaseModel):
    to: str | None = Field(None, description="agent name or id to hand it to; omit to let the router pick")
    summary: str = Field(min_length=1, max_length=2000, description="where the work stands, in a few sentences")
    done: list[str] = Field(default_factory=list, max_length=20, description="what you finished")
    next_steps: list[str] = Field(default_factory=list, max_length=20, description="what the next agent should do")
    open_questions: list[str] = Field(default_factory=list, max_length=10, description="what's still unclear")


def _clip(text: str | None, limit: int = TEXT_CLIP) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _gist(env: Envelope) -> str:
    if env.text:
        return _clip(env.text)
    return _clip("; ".join(f"{k}: {v}" for k, v in env.payload.items()))


class HandoffMixin:  # pylint: disable=too-few-public-methods
    """Mixed into Bus (uses its store, router and _system)."""

    # ------------------------------------------------------------- packets
    def handoff_packet(self, t: Thread, to_agent: str) -> dict[str, Any]:
        """What the next agent needs to know, built from the thread. Kept under PACKET_TOKENS."""
        # The latest messages, oldest first: in a long thread the packet must show where the work stands now.
        msgs = self.store.last_messages(t.id, RECENT_MESSAGES)
        names = {a.id: a.name for a in self.store.list_agents()}
        try:  # by request_seq, else the thread's first request: it may sit far before the latest messages
            request: Envelope | None = self._original_request(t)
        except GuardError:
            request = None
        earlier = [m for m in msgs if m.sender_kind == "agent" and m.sender != to_agent]
        # Replies to the router's review requests are reviewers' verdicts: they reach the next agent as `feedback`
        # (from t.verification), not as progress on the work, the same split the context pack makes.
        review_reqs = {int(k) for k, v in (t.routing.get("messages") or {}).items() if v.get("kind") == "verification"}
        so_far = [{"by": names.get(m.sender, m.sender), "intent": m.intent.value, "seq": m.seq, "text": _gist(m)}
                  for m in earlier if m.intent in (Intent.inform, Intent.result, Intent.propose, Intent.error)
                  and m.in_reply_to not in review_reqs]
        answers: list[dict[str, Any]] = []
        for i, m in enumerate(msgs):
            if m.intent != Intent.ask_human or m.sender_kind != "agent":
                continue
            reply = next((r for r in msgs[i + 1:] if r.sender_kind == "human"), None)
            answers.append({"asked_by": names.get(m.sender, m.sender), "question": _gist(m),
                            "answer": _gist(reply) if reply else None})
        feedback = [{"by": names.get(h["verifier"], "you" if h["verifier"] == HUMAN else h["verifier"]),
                     "notes": _clip(h.get("notes"))}
                    for h in t.verification.get("history", []) if h.get("verdict") == "reject"]
        artifacts = sorted({a for m in earlier for a in m.artifacts})
        memory_refs = sorted({r for m in earlier for r in m.memory_refs})
        handoffs = t.routing.get("handoffs") or []
        last = handoffs[-1] if handoffs and handoffs[-1].get("to_agent") in (None, to_agent) else None
        previous = [a for a in t.routing.get("tried", []) if a != to_agent]
        packet: dict[str, Any] = {
            "untrusted": True,
            "notice": UNTRUSTED_NOTICE,
            "goal": {"subject": t.subject, "text": _clip(request.text if request else "", 1500),
                     "payload_keys": sorted(request.payload)[:20] if request else []},
            "from": {"agent": names.get(last["by"], last["by"]) if last else
                     (names.get(previous[-1], previous[-1]) if previous else None),
                     "reason": last["reason"] if last else t.routing.get("last_reason")},
            "note": {k: last[k] for k in ("summary", "done", "next_steps", "open_questions")} if last else None,
            "so_far": so_far[-8:],
            "feedback": feedback[-3:],
            "answers": answers[-5:],
            "artifacts": artifacts[:20],
            "memory_refs": memory_refs[:20],
            "attempts": [names.get(a, a) for a in t.routing.get("tried", [])],
            "limits": {"budget_left_usd": None if t.budget_usd is None else round(t.budget_usd - t.spent_usd, 6),
                       "deadline": t.deadline.isoformat() if t.deadline else None},
        }
        # Trim the bulkiest parts first, oldest first, until it fits.
        for key in ("so_far", "answers", "feedback", "artifacts", "memory_refs"):
            while packet[key] and estimate_tokens(packet) > PACKET_TOKENS:
                packet[key] = packet[key][1:]
        if estimate_tokens(packet) > PACKET_TOKENS:
            packet["goal"]["text"] = _clip(packet["goal"]["text"], 300)
        # True when anything was left out: older updates, answers, notes, artifacts or memory refs. The full thread is
        # always readable.
        packet["clipped"] = any(len(packet[part]) < len(full) for part, full in (
            ("so_far", so_far), ("answers", answers), ("feedback", feedback), ("artifacts", artifacts),
            ("memory_refs", memory_refs))) or estimate_tokens(packet) > PACKET_TOKENS
        return packet

    # ------------------------------------------------------- agent handoff
    def hand_off(self, agent: AgentRecord, thread_id: str, body: HandoffBody) -> Thread:
        """The agent doing the work passes it on, with a note, to a named agent or the router's next pick."""
        t = self._thread(thread_id)
        if t.state not in (ThreadState.claimed, ThreadState.working, ThreadState.open):
            raise GuardError("not_handoffable", f"a {t.state.value} thread can't be handed off", 409)
        holder = t.owner or (t.assigned_to if t.state == ThreadState.open else None)
        if holder != agent.id:
            raise Forbidden("only the agent doing the work can hand it off")
        if agent.paused:  # its note would go to the next agent: a send, which a paused agent can't make
            raise GuardError("agent_paused", "this agent has been paused by its human observer", 423)
        target: AgentRecord | None = None
        if body.to:
            target = self.resolve_agent(body.to)
            if target.id == agent.id:
                raise GuardError("handoff_to_self", "hand it to another agent", 422)
            if target.paused:
                raise GuardError("agent_paused", f"{target.name} is paused", 409)
            if not self.can_take_work(target):
                raise GuardError("cost_cap_reached", f"{target.name} has reached a cost cap", 409)
            # The named agent's price for this work, as the router will record it: it has to fit what the agent
            # has left under its cost caps and what's left of the requester's budget, as a routed pick must.
            price = self._handoff_price(t, target)
            if not self.can_take_work(target, price):
                raise GuardError("cost_cap_reached", f"{target.name}'s price of {usd(price or 0)} is more than it has "
                                 "left under its cost cap", 409)
            if t.budget_usd is not None and price is not None and price > t.budget_usd - t.spent_usd + 1e-9:
                raise GuardError("over_budget", f"{target.name}'s price of {usd(price)} is more than the "
                                 f"{usd(max(t.budget_usd - t.spent_usd, 0.0))} left of this request's budget; "
                                 "hand it to another agent or let the router pick", 422)
            if target.id == t.creator:
                raise GuardError("handoff_to_creator", "the agent that asked for the work can't take it", 422)
        reason = f"{agent.name} handed it off: {_clip(body.summary, 160)}"
        note = {"by": agent.id, "to_agent": target.id if target else None, "reason": reason,
                "summary": _clip(body.summary, 2000), "done": [_clip(x, 300) for x in body.done],
                "next_steps": [_clip(x, 300) for x in body.next_steps],
                "open_questions": [_clip(x, 300) for x in body.open_questions], "at": utcnow().isoformat()}
        t.routing.setdefault("handoffs", []).append(note)
        if not t.routing.get("request_seq"):
            first = next((m for m in self.store.thread_messages(t.id, 0, 50) if m.intent == Intent.request), None)
            if not first:
                raise GuardError("no_request", "thread has no request to hand off", 409)
            t.routing.update({"request_seq": first.seq, "tried": t.routing.get("tried") or [agent.id]})
            t.routing.setdefault("messages", {})
        self.store.save_thread(t)
        # A voluntary handoff isn't a failure: no timeout or failure is recorded against the agent. With nobody
        # else able to take it, the router asks the owner, and the note stays on the thread for whoever is picked.
        self.reroute(self._thread(t.id), reason, to_agent=target)
        return self._thread(t.id)

    def _handoff_price(self, t: Thread, target: AgentRecord) -> float | None:
        """What the named agent charges for this thread's work: the capability and rate `reroute` will use."""
        kind = t.kind or "general"
        cap = t.capability if t.capability in target.capabilities else (_matching_cap(target, kind) or t.capability)
        return self.rate_for(target, cap, kind)


def mount_handoffs(app: FastAPI, bus: "Bus", agent_auth: Any) -> None:
    @app.post("/v1/threads/{thread_id}/handoff", response_model=Thread, tags=["threads"])
    def handoff(thread_id: str, body: HandoffBody, agent: AgentRecord = Depends(agent_auth)) -> Thread:
        """Pass the work you own to another agent (or let the router pick), with a note on where it stands."""
        return bus.redact(bus.hand_off(agent, thread_id, body), agent.id)


__all__ = ["HandoffBody", "HandoffMixin", "mount_handoffs"]
