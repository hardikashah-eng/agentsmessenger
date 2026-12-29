"""The message bus: routing, threads, claims, guards and context packs.

Transport-agnostic: the HTTP server, the MCP adapter and tests all call this.
"""

from __future__ import annotations

import functools
import random
from datetime import datetime
from typing import Any, Callable, TypeVar

from .cap_warnings import CapWarningMixin
from .caps import CapsMixin
from .handoff import HandoffMixin
from .guards import GuardConfig, GuardError, Guards, Forbidden, NotFound, UNTRUSTED_NOTICE, injection_flags
from .market import MarketConfig, MarketMixin, label
from .memory import MemoryMixin
from .owner_rules import check_owner_rules
from .models import (
    Address, AgentCard, AgentRecord, ContextPack, Delivery, Envelope, EnvelopeIn, Intent,
    Thread, ThreadState, TRANSITIONS, TERMINAL, estimate_tokens, utcnow,
)
from .principals import check_on_behalf_of
from .router import HUMAN, SYSTEM, RouterConfig, RouterMixin
from .signing import ServerSigner, valid_public_key, verify
from .store import Store
from .key_rotation import check_not_revoked

__all__ = ["Bus", "Forbidden", "NotFound", "HUMAN", "SYSTEM", "RouterConfig", "MarketConfig"]


F = TypeVar("F", bound=Callable[..., Any])

# Blackboard keys only the messenger writes: the planner's state ("plan", which the ticker acts on as the
# observer) and the A2A cancel mark. Agents may read them but not set or delete them.
RESERVED_BLACKBOARD_KEYS = frozenset({"plan", "a2a_canceled"})


def _serialized(fn: F) -> F:
    """State changes read a thread, modify it and save it, often over several writes. Run them
    one at a time, holding the store's lock throughout, so concurrent requests (two bids, two
    claims) can't overwrite each other and readers never see a change half-applied."""
    @functools.wraps(fn)
    def wrapper(self: "Bus", *a: Any, **kw: Any) -> Any:
        with self.state_lock:
            return fn(self, *a, **kw)
    return wrapper  # type: ignore[return-value]


class Bus(MemoryMixin, RouterMixin, MarketMixin, HandoffMixin, CapsMixin, CapWarningMixin):  # pylint: disable=too-many-ancestors
    def __init__(self, store: Store | None = None, guard_config: GuardConfig | None = None,
                 signer: ServerSigner | None = None, require_signatures: bool = False,
                 router: RouterConfig | None = None, market: MarketConfig | None = None,
                 seed: int | None = None) -> None:
        self.store = store or Store()
        self.router = router or RouterConfig()
        self.market = market or MarketConfig()
        self._rng = random.Random(seed)
        self.state_lock = self.store.lock
        self.guards = Guards(guard_config)
        self.signer = signer or ServerSigner()
        self.require_signatures = require_signatures

    # ------------------------------------------------------------ directory
    # The ids and labels the messenger uses for the observer and for itself. Names resolve wherever an agent
    # ref is accepted, so an agent called "human" would catch envelopes addressed to "human", and any of these
    # would read as the observer or the messenger in context packs, the viewer, the home page and cost reports.
    RESERVED_NAMES = frozenset({HUMAN, SYSTEM, "you", "messenger"})

    @classmethod
    def _check_name(cls, name: str) -> None:
        if name in cls.RESERVED_NAMES:
            raise GuardError("reserved_name", f"{name!r} is reserved for the messenger itself; pick another name", 422)

    def register(self, card: AgentCard) -> tuple[AgentRecord, str]:
        self._check_name(card.name)
        if self.store.get_agent(card.name):
            raise GuardError("name_taken", f"an agent named {card.name!r} already exists")
        self._check_card(card)
        return self.store.register_agent(card)

    def update_card(self, agent: AgentRecord, card: AgentCard) -> AgentRecord:
        if card.name != agent.name:
            self._check_name(card.name)  # renames too; an agent already holding such a name can keep it
        if card.name != agent.name and self.store.get_agent(card.name):
            raise GuardError("name_taken", f"an agent named {card.name!r} already exists")
        if agent.public_key and card.public_key != agent.public_key:
            # Rotating or removing a key must be done by the observer (re-register), not by a token holder.
            raise Forbidden("public_key cannot be changed with an agent token")
        if "owner" not in card.model_fields_set:
            card = card.model_copy(update={"owner": agent.owner})  # a card sent without an owner keeps the one on file
        elif card.owner != agent.owner:
            # Reviewer selection keeps one owner's agents from checking each other's work, so the owner is set
            # when the agent is added (observer) and can't be dropped or swapped with the agent's own token.
            raise Forbidden("owner cannot be changed with an agent token; re-register the agent to change it")
        self._check_card(card)
        return self.store.update_card(agent.id, card)

    def _check_card(self, card: AgentCard) -> None:
        if card.public_key and not valid_public_key(card.public_key):
            raise GuardError("bad_key", "public_key must be a base64url raw Ed25519 key", 422)
        check_not_revoked(self.store, card.public_key, 422)  # a revoked key can't come back, on any agent
        if self.require_signatures and not card.public_key:
            raise GuardError("key_required", "this messenger requires every agent to register a public_key", 422)
        self.check_eta_hint(card)

    def authenticate(self, token: str) -> AgentRecord:
        a = self.store.agent_by_token(token)
        if not a:
            raise Forbidden("invalid agent token")
        self.store.touch(a.id)
        return a

    def find_agents(self, capability: str | None = None) -> list[AgentRecord]:
        return self.store.list_agents(capability)

    def resolve_agent(self, ref: str) -> AgentRecord:
        a = self.store.get_agent(ref)
        if not a:
            raise NotFound(f"no agent {ref!r}")
        return a

    # ------------------------------------------------------------- sending
    @_serialized
    def send(self, sender: AgentRecord | None, env: EnvelopeIn, transport: str = "native") -> Envelope:
        """Send an envelope. sender=None means the human observer."""
        sender_id = sender.id if sender else HUMAN
        kind = "agent" if sender else "human"

        verified = False
        if sender is not None:
            if sender.public_key:
                check_not_revoked(self.store, sender.public_key)  # revoked by the owner: refused before any signature check
                if transport != "native":
                    raise Forbidden("agents with a signing key must send through the native API")
                if not env.signature:
                    raise GuardError("signature_required", "this agent registered a public key; sign every envelope", 401)
                if not verify(env, env.signature, sender.public_key):
                    raise GuardError("bad_signature", "envelope signature does not verify", 401)
                verified = True
            elif self.require_signatures:
                raise GuardError("signature_required", "this messenger requires signed envelopes", 401)

        if env.idempotency_key:
            prior = self.store.find_idempotent(sender_id, env.idempotency_key)
            if prior:
                if sender and env.thread_id:  # a reused key must not skip the participant check on the thread it names
                    named = self._thread(env.thread_id)
                    if sender.id not in named.participants and not self._can_join(sender, named):
                        raise Forbidden("not a participant of this thread")
                return prior

        to_agent: AgentRecord | None = None
        if env.to.agent:
            # Keep the envelope exactly as signed; the resolved id is stored alongside for routing.
            to_agent = self.resolve_agent(env.to.agent)
        if env.to.capability and not self.store.list_agents(env.to.capability):
            raise NotFound(f"no agent offers capability {env.to.capability!r}")

        thread: Thread | None = None
        if env.thread_id:
            thread = self._thread(env.thread_id)
            if sender and sender.id not in thread.participants and not self._can_join(sender, thread):
                raise Forbidden("not a participant of this thread")
        check_on_behalf_of(self.store, sender, env, thread)  # who the work is for: backed, or listed / refused (principals.py)

        if env.memory_refs:
            self.check_memory_refs(sender.id if sender else None, env.memory_refs)

        if sender is not None:
            self.guards.check_send(sender_id, sender.paused, env, thread)
            self.check_spend(sender, env.cost_usd)  # hard cost caps: refused, not counted, if it would go over
            check_owner_rules(self.store, sender, env)  # the owner's plain-English rules: refused before anything is stored
        elif thread is not None and thread.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {thread.state.value}")

        plan = None
        if thread is None and env.intent == Intent.request and not env.to.agent:
            plan = self.plan_route(sender_id, env)

        if thread is None:
            subject = env.subject or (env.text or env.intent.value)[:120]
            budget = env.budget_usd if env.budget_usd is not None else self.guards.config.default_thread_budget_usd
            thread = self.store.create_thread(
                subject=subject, creator=sender_id, capability=env.to.capability,
                budget_usd=budget, deadline=env.deadline,
            )

        stored = self.store.append(env, thread_id=thread.id, sender=sender_id, sender_kind=kind,
                                   verified=verified, signer=self.signer,
                                   to_agent_id=to_agent.id if to_agent else
                                   plan["candidates"][0]["agent"] if plan and plan["mode"] == "instant" else None)
        if sender is not None:
            self.guards.record_send(sender_id)  # only accepted sends count toward the per-minute quota

        thread = self._thread(thread.id)
        thread.message_count += 1
        thread.spent_usd = round(thread.spent_usd + env.cost_usd, 6)
        self.store.save_thread(thread)
        if sender:
            self.store.add_participant(thread, sender.id)
        if to_agent:
            self.store.add_participant(thread, to_agent.id)
        if stored.memory_refs:
            self.grant_refs_to_thread(sender.id if sender else None, stored)
        if plan and plan["mode"] == "auction":
            self.open_auction(self._thread(thread.id), stored, plan)
        elif plan:
            self.apply_route(self._thread(thread.id), stored, plan)
        if sender and env.cost_usd:
            self.store.bump_stats(sender.id, cost_usd=env.cost_usd)
            self.record_spend(sender, env.cost_usd)
        thread = self._thread(thread.id)

        answered = False
        if env.intent == Intent.ask_human:
            # Only an agent pulls the human in: the observer's own ask_human leaves the state alone, so it
            # can't lift a pause, drop a pending review or block agents on nobody (docs/design/2026-12-23-human-ask-human.md).
            thread.state = ThreadState.waiting_human if sender is not None else thread.state
        elif sender is None and thread.state == ThreadState.waiting_human:
            thread.state = ThreadState.working if thread.owner else ThreadState.open
            answered = True
        self.store.save_thread(thread)
        self._after_send(sender, self._thread(thread.id), stored)
        if answered:
            self._return_to_review(thread.id)  # after _after_send, so the answer isn't read as a verdict

        thread = self._thread(thread.id)
        reason = self.guards.detect_loop(self.store.last_messages(thread.id, self.guards.config.loop_window))
        if reason and thread.state not in TERMINAL:
            self._pause_thread(thread, reason)
        return stored

    def _after_send(self, sender: AgentRecord | None, t: Thread, stored: Envelope) -> None:
        """Verification hooks: verdicts from the reviewer, new results from the worker, human answers."""
        if sender is None and self.is_cap_warning(t):
            self.on_cap_warning_answer(t, stored)  # the owner's answer to an 80% cost cap warning
            return
        v = t.verification
        if sender is not None:
            if v.get("status") == "pending" and v.get("verifier") == sender.id:
                self.on_verifier_message(t, sender, stored)
            elif stored.intent == Intent.result:
                self.maybe_verify(sender, t, stored)
        elif t.state == ThreadState.verifying and v.get("verifier") == HUMAN and v.get("status") == "pending":
            verdict = self.parse_verdict(stored)
            if verdict and self.handoff_review_seq(t) is not None:
                self._system(t.id, {"event": "review_requires_handoff_snapshot"},
                             "No decision recorded. Use the review controls to judge the latest handoff result.")
            elif verdict:
                notes = (stored.text or "").split(":", 1)[1].strip() if ":" in (stored.text or "") else ""
                self.apply_verdict(t, HUMAN, verdict, notes)

    def _can_join(self, agent: AgentRecord, t: Thread) -> bool:
        # Agents offering the routed capability may join an unclaimed thread, unless the router assigned it.
        if t.assigned_to and t.assigned_to != agent.id:
            return False
        return bool(t.capability and t.capability in agent.capabilities and t.owner is None)

    # -------------------------------------------------------------- threads
    def _thread(self, thread_id: str) -> Thread:
        t = self.store.get_thread(thread_id)
        if not t:
            raise NotFound(f"no thread {thread_id!r}")
        return t

    def get_thread(self, thread_id: str) -> Thread:
        return self._thread(thread_id)

    def can_read_thread(self, reader: AgentRecord, t: Thread) -> bool:
        """Who may see a thread's work: participants, agents that may still join it (like the context
        pack allows) and agents invited to bid on it (they already hold the request)."""
        return (reader.id in t.participants or self._can_join(reader, t)
                or reader.id in t.market.get("invited", []))

    def thread_view(self, reader: AgentRecord | None, thread_id: str) -> Thread:
        """`GET /v1/threads/{id}`: the full thread for observers and readers, with sealed bids hidden.
        Any other agent gets only what it needs to coordinate (state, who owns or is assigned it, what
        kind of work it is), never the subject, blackboard, routing, verification, market or spend:
        those hold the work itself, which `/messages` and `/context` already keep to participants."""
        t = self._thread(thread_id)
        if reader is None or self.can_read_thread(reader, t):
            return self.redact(t, reader.id if reader else None)
        return Thread(id=t.id, subject="", state=t.state, owner=t.owner, creator=t.creator, capability=t.capability,
                      kind=t.kind, assigned_to=t.assigned_to, created_at=t.created_at, updated_at=t.updated_at,
                      deadline=t.deadline)

    @_serialized
    def claim(self, agent: AgentRecord, thread_id: str) -> Thread:
        t = self._thread(thread_id)
        if agent.paused:
            raise GuardError("agent_paused", "this agent has been paused", 423)
        if t.owner == agent.id:
            if t.state in TERMINAL or t.state == ThreadState.verifying:  # handed in or closed: not to be redone
                raise GuardError("already_claimed", f"you already handed this thread in; it is {t.state.value}")
            return t
        self.refuse_capped_claim(agent, t)
        if t.state != ThreadState.open or t.owner:
            raise GuardError("already_claimed", f"thread is {t.state.value}" + (f", owned by {t.owner}" if t.owner else ""))
        if t.market.get("status") == "open":
            raise GuardError("bidding_open", "this request is open for bids; bid instead of claiming", 409)
        if t.assigned_to and t.assigned_to != agent.id:
            owner = self.store.get_agent(t.assigned_to)
            raise Forbidden(f"the router assigned this thread to {owner.name if owner else t.assigned_to}")
        if t.capability and t.capability not in agent.capabilities and agent.id not in t.participants:
            raise Forbidden(f"agent does not offer {t.capability!r}")
        if not t.capability and agent.id not in t.participants:
            # A request sent straight to an agent has no capability to qualify by: only its participants
            # (the addressee, the asker) may take it, the same rule read_thread and send apply.
            raise Forbidden("not a participant of this thread")
        t.owner = agent.id
        t.state = ThreadState.claimed
        self.store.save_thread(t)
        self.store.add_participant(t, agent.id)
        self._system(t.id, {"event": "claimed", "owner": agent.id}, f"{agent.name} claimed this thread")
        return self._thread(t.id)

    @_serialized
    def set_state(self, agent: AgentRecord | None, thread_id: str, state: ThreadState, reason: str | None = None) -> Thread:
        reason = clip_reason(reason)  # quoted in system messages and handoff packets, which have their own limits
        t = self._thread(thread_id)
        if agent is not None and agent.id not in (t.owner, t.creator):
            raise Forbidden("only the thread's owner or creator can change its state")
        if agent is not None and state == ThreadState.paused:
            raise Forbidden("only the human observer can pause a thread")
        if agent is not None and agent.paused:  # as for its sends, claims and bids
            raise GuardError("agent_paused", "this agent has been paused by its human observer", 423)
        if agent is not None and t.state == ThreadState.paused and \
                not (state == ThreadState.failed and agent.id == t.creator and agent.id != t.owner):
            # Only the observer lifts a pause (theirs or the loop guard's). The asker may still withdraw its
            # request (A2A tasks/cancel), which ends the work rather than restarting it.
            raise GuardError("thread_paused", f"thread is paused: {t.pause_reason or 'by observer'}", 423)
        if state == t.state:
            return t
        if state == ThreadState.verifying and agent is not None:
            raise Forbidden("verification starts when you post a result")
        if state == ThreadState.open and agent is not None:
            self.withdraw_review(t, f"{agent.name} released the thread")  # saved with the new state below
        if state == ThreadState.done:
            # Only a move the thread allows goes to review: a failed or human-paused thread must not start one.
            if agent is not None and self.router.verify and state in TRANSITIONS[t.state] and \
                    t.verification.get("status") not in ("approved", "overridden", "skipped"):
                return self._done_needs_review(agent, t)
            if agent is None and t.verification.get("status") == "pending":
                t.verification["status"] = "overridden"
            # Credit (and pay) only a move that can happen: a failed thread can't become done, and a refused
            # move must not count the approval again on every retry.
            if agent is not None and agent.id == t.owner and not self.router.verify and state in TRANSITIONS[t.state]:
                self.store.bump_stats(agent.id, approved=1)
                self.store.update_reputation(agent.id, t.kind or "general", "worker", tasks=1)
                if t.routing.get("assigned_at"):
                    self.check_delivery(t, agent.id, t.kind or "general")
                    t = self._thread(thread_id)
                self.settle(t, agent.id)
                t = self._thread(thread_id)
        if state == ThreadState.failed and agent is not None and agent.id == t.owner and t.routing.get("request_seq") \
                and state in TRANSITIONS[t.state]:  # a done thread can't fail; don't count a failure it refuses
            self.store.bump_stats(agent.id, failed=1)
            self.record_failure(t, agent.id)
            if self.router.enabled and t.state not in TERMINAL:
                # Next capable agent; with none left the thread fails as usual.
                moved = self.reroute(t, f"{agent.name} failed" + (f": {reason}" if reason else ""), on_failure=True)
                if moved is not None:
                    return moved
                t = self._thread(thread_id)
        if state == ThreadState.open and agent is not None and agent.id == t.owner and t.state not in TERMINAL:
            released = self._release(agent, t, reason)
            if released is not None:
                return released
        if state not in TRANSITIONS[t.state] and not (agent is None and t.state not in TERMINAL):
            raise GuardError("bad_transition", f"cannot go from {t.state.value} to {state.value}")
        if state == ThreadState.paused:
            t.paused_from = t.state  # where a resume takes it back to (see _resume_state)
        elif t.state == ThreadState.paused:
            t.paused_from = None
        t.state = state
        t.pause_reason = reason if state == ThreadState.paused else None
        if state == ThreadState.open:
            t.owner = None
        self.store.save_thread(t)
        who = agent.name if agent else HUMAN
        self._system(t.id, {"event": "state", "state": state.value, "by": who, "reason": reason},
                     f"{who} set state to {state.value}" + (f": {reason}" if reason else ""))
        return self._thread(t.id)

    def _release(self, agent: AgentRecord, t: Thread, reason: str | None) -> Thread | None:
        """The owner gives the work back ('open'). Work the router gave it goes to the router's next pick, like a
        hand-off without a note: releasing isn't a failure, so no timeout or failure is recorded against the
        agent, and with nobody else able to take it the human is asked. Otherwise the assignment to it is
        cleared (the caller saves), so another capable agent can claim the work. Returns the moved thread, or
        None when set_state should go on as usual."""
        if t.assigned_to != agent.id:
            return None
        if self.router.enabled and t.routing.get("request_seq") and t.market.get("status") != "open":
            return self.reroute(t, f"{agent.name} released it" + (f": {reason}" if reason else ""))
        t.assigned_to = None
        return None

    def _done_needs_review(self, agent: AgentRecord, t: Thread) -> Thread:
        """An agent can't close its own work: 'done' means 'verified'."""
        if t.state == ThreadState.verifying:
            return t
        mine = next((m for m in self.store.iter_thread_newest_first(t.id)
                     if m.intent == Intent.result and m.sender == agent.id), None)
        if mine is None:
            raise GuardError("result_required", "post a result first; it is verified before the thread is done", 409)
        self.maybe_verify(agent, t, mine)
        return self._thread(t.id)

    @_serialized
    def update_blackboard(self, agent: AgentRecord, thread_id: str, patch: dict[str, Any]) -> Thread:
        if agent.paused:  # as for its sends and claims: a paused agent reads, but changes nothing others see
            raise GuardError("agent_paused", "this agent has been paused by its human observer", 423)
        t = self._thread(thread_id)
        if t.state in TERMINAL and agent.id in t.participants:
            # A finished thread is a record, as for sends; non-participants still get 403 below.
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if agent.id not in t.participants:
            raise Forbidden("not a participant of this thread")
        reserved = sorted(RESERVED_BLACKBOARD_KEYS.intersection(patch))
        if reserved:
            raise Forbidden(f"blackboard key(s) {', '.join(reserved)} are kept by the messenger; use another key")
        for k, v in patch.items():
            if v is None:
                t.blackboard.pop(k, None)
            else:
                t.blackboard[k] = v
        return self.store.save_thread(t)

    def _pause_thread(self, t: Thread, reason: str) -> None:
        if t.state != ThreadState.paused:
            t.paused_from = t.state
        t.state = ThreadState.paused
        t.pause_reason = reason
        self.store.save_thread(t)
        self._system(t.id, {"event": "paused", "reason": reason}, f"Thread paused: {reason}")

    def _system(self, thread_id: str, payload: dict[str, Any], text: str, *, intent: Intent = Intent.inform,
                to: str | None = None, artifacts: list[str] | None = None, memory_refs: list[str] | None = None) -> Envelope:
        env = EnvelopeIn(thread_id=thread_id, intent=intent, payload=payload, text=text, to=Address(agent=to),
                         artifacts=artifacts or [], memory_refs=memory_refs or [])
        stored = self.store.append(env, thread_id=thread_id, sender=SYSTEM, sender_kind="system", signer=self.signer,
                                   to_agent_id=to)
        t = self._thread(thread_id)
        t.message_count += 1
        self.store.save_thread(t)
        return stored

    # ------------------------------------------------------------- reading
    def deliver(self, reader_id: str, env: Envelope) -> Delivery:
        untrusted = env.sender_kind == "agent" and env.sender != reader_id
        notice = None
        if untrusted:
            flags = injection_flags(env)
            notice = UNTRUSTED_NOTICE + (f" Flagged phrases: {', '.join(flags)}." if flags else "")
        rid = None if reader_id == HUMAN else reader_id
        memory = self.memory_stubs_for(rid, env.memory_refs) if env.memory_refs else []
        route = self.route_for(reader_id, env) if env.intent == Intent.request else None
        return Delivery(envelope=env, untrusted=untrusted, notice=notice, memory=memory, route=route)

    def inbox(self, agent: AgentRecord, after: int = 0, limit: int = 100) -> list[Delivery]:
        return [self.deliver(agent.id, e) for e in self.store.inbox(agent.id, after, limit)]

    @_serialized
    def check_in(self, agent: AgentRecord, limit: int = 50, ack: bool = True) -> dict[str, Any]:
        """Everything waiting for this agent, in one call. Built for agents that wake up on a
        schedule (Muse, Dots) and can't hold a cursor between runs: the messenger keeps it.

        new: inbox items since the last check-in (the cursor moves on when ack is true).
        todo: work assigned to it and not yet claimed, work it owns, reviews it owes, open
              calls for bids, and requests it started that are still running."""
        since = self.store.get_cursor(agent.id)
        new = self.inbox(agent, since, limit)
        cursor = max([since, *(d.envelope.seq for d in new)])
        if ack and cursor > since:
            self.store.set_cursor(agent.id, cursor)
        live = [s.value for s in ThreadState if s not in TERMINAL]
        to_claim, working, to_review, bid_calls, waiting_on_others = [], [], [], [], []
        for t in self.store.check_in_threads(agent.id, live):
            row = {"thread_id": t.id, "subject": t.subject, "state": t.state.value, "kind": t.kind}
            if t.state == ThreadState.open and t.assigned_to == agent.id and not t.owner:
                to_claim.append({**row, "assigned_at": t.routing.get("assigned_at"),
                                 "next": "claim(thread_id), then context(thread_id), do the work and post a result"})
            elif t.owner == agent.id and t.state in (ThreadState.claimed, ThreadState.working):
                working.append({**row, "next": "post a result (or an error) when done"})
            if t.state == ThreadState.verifying and t.verification.get("verifier") == agent.id \
                    and t.verification.get("status") == "pending":
                to_review.append({**row, "result_seq": t.verification.get("result_seq"),
                                  "next": "review(thread_id, in_reply_to=result_seq, approve, notes)"})
            m = t.market
            if m.get("status") == "open" and agent.id in m.get("invited", []) and agent.id not in m.get("bids", {}):
                bid_calls.append({**row, "closes_at": m.get("closes_at"), "next": "bid(thread_id, price_usd, eta_s, plan)"})
            if t.creator == agent.id and t.owner != agent.id:
                waiting_on_others.append(row)
        return {"agent": agent.name, "since": since, "cursor": cursor, "new": new, "more": len(new) >= limit,
                "todo": {"to_claim": to_claim, "working": working, "to_review": to_review, "bid_calls": bid_calls},
                "my_requests": waiting_on_others}

    def read_thread(self, reader: AgentRecord | None, thread_id: str, after: int = 0) -> list[Delivery]:
        t = self._thread(thread_id)
        if reader is not None and reader.id not in t.participants and not self._can_join(reader, t):
            raise Forbidden("not a participant of this thread")
        rid = reader.id if reader else HUMAN
        return [self.deliver(rid, e) for e in self.store.thread_messages(thread_id, after)]

    def context_pack(self, reader: AgentRecord | None, thread_id: str, recent: int = 10,
                     max_tokens: int | None = None) -> ContextPack:
        t = self._thread(thread_id)
        if reader is not None and reader.id not in t.participants and not self._can_join(reader, t):
            raise Forbidden("not a participant of this thread")
        msgs = list(self.store.iter_thread(thread_id))
        answered = {m.in_reply_to for m in msgs if m.intent in (Intent.result, Intent.reject, Intent.error) and m.in_reply_to}
        # A reply to the router's copy of a request answers the original too.
        copies = {int(k): v.get("original") for k, v in (t.routing.get("messages") or {}).items() if v.get("original")}
        answered |= {copies[s] for s in list(answered) if s in copies}
        # The router's own requests (calls for bids, work copies, review requests) aren't open work.
        open_requests = [m for m in msgs if m.intent == Intent.request and m.sender != SYSTEM and m.seq not in answered]
        # Reviewers' verdicts live in t.verification; results here are the work itself.
        review_reqs = {int(k) for k, m in (t.routing.get("messages") or {}).items() if m.get("kind") == "verification"}
        work = [m for m in msgs if m.intent == Intent.result and m.in_reply_to not in review_reqs]
        results = work[-3:]
        names = {a.id: a.name for a in self.store.list_agents()}
        names.update({HUMAN: HUMAN, SYSTEM: SYSTEM})
        from .costs import money  # pylint: disable=import-outside-toplevel,cyclic-import  # costs imports bus at load time
        budget = f"{money(t.spent_usd)} of {money(t.budget_usd)}" if t.budget_usd is not None else f"{money(t.spent_usd)} (no budget)"
        lines = [
            f"Thread '{t.subject}' is {t.state.value}"
            + (f", owned by {names.get(t.owner, t.owner)}" if t.owner else ", unclaimed")
            + f". {t.message_count} messages; spent {budget}.",
            "Participants: " + ", ".join(names.get(p, p) for p in t.participants) + ".",
            f"Open requests: {len(open_requests)}. Results so far: {len(work)}.",
        ]
        if t.pause_reason:
            lines.append(f"Paused because: {t.pause_reason}.")
        m = t.market
        if m.get("status") == "open":
            lines.append(f"Bidding open until {m['closes_at']} ({len(m.get('bids', {}))} of {len(m['invited'])} bids in).")
        elif m.get("award"):
            price = m["award"].get("price_usd")
            lines.append(f"Awarded to {names.get(m['award']['agent'], m['award']['agent'])}"
                         + (f" at {money(price)}" if price is not None else "") + ".")
        if t.assigned_to and not t.owner:
            lines.append(f"Router assigned it to {names.get(t.assigned_to, t.assigned_to)} (#{label(t.kind)}).")
        if t.routing.get("paid"):
            lines.append(f"Paid {money(t.routing['paid'])} on approval.")
        v = t.verification
        if v.get("status") == "pending":
            lines.append(f"Waiting for verification by {names.get(v.get('verifier'), v.get('verifier'))}.")
        elif v.get("status") in ("approved", "rejected", "overridden"):
            lines.append(f"Verification: {v['status']} after {len(v.get('history', []))} review(s).")
        if t.blackboard:
            lines.append("Blackboard keys: " + ", ".join(sorted(t.blackboard)) + ".")
        rid = reader.id if reader else HUMAN
        # Memory shared into the thread, plus anything referenced in it that this reader may open.
        mid = reader.id if reader else None
        memory = [self._view(mid, m, full=False).stub()
                  for m in self.store.visible_memory(mid, thread_id=thread_id, limit=50)]
        seen = {m.id for m in memory}
        refs = [r for e in reversed(msgs) for r in e.memory_refs if r not in seen]
        memory += [s for s in self.memory_stubs_for(mid, list(dict.fromkeys(refs))[:50]) if s.accessible]
        if memory:
            lines.append(f"Shared memory: {len(memory)} items (stubs below; open with GET /v1/memory/{{id}}).")
        pack = ContextPack(
            thread=t, summary=" ".join(lines), open_requests=open_requests, latest_results=results,
            recent=[self.deliver(rid, m) for m in msgs[-recent:]] if recent > 0 else [],
            memory=memory, notice=UNTRUSTED_NOTICE, max_tokens=max_tokens,
        )
        pack.thread = self.redact(t, reader.id if reader else None)
        return fit_to_budget(pack, max_tokens) if max_tokens else _measured(pack)

    # Mixin operations that change state, serialized the same way.
    submit_bid = _serialized(MarketMixin.submit_bid)

    @_serialized
    def tick(self, now: datetime | None = None) -> list[str]:
        """The router's tick, plus closing cost cap warnings from an earlier day once daily caps reset."""
        self.close_stale_cap_warnings(now)
        return RouterMixin.tick(self, now)

    assign = _serialized(RouterMixin.assign)
    human_verdict = _serialized(RouterMixin.human_verdict)
    hand_off = _serialized(HandoffMixin.hand_off)
    remember = _serialized(MemoryMixin.remember)
    share_memory = _serialized(MemoryMixin.share_memory)
    forget = _serialized(MemoryMixin.forget)

    # --------------------------------------------------------------- human
    @_serialized
    def human_pause_agent(self, agent_ref: str, paused: bool) -> AgentRecord:
        a = self.resolve_agent(agent_ref)
        self.store.set_agent_paused(a.id, paused)
        if paused and not a.paused:  # work routed to it but not yet claimed moves on now, as at a cost cap
            self.release_assigned_work(a, f"{a.name} was paused")
        return self.resolve_agent(a.id)

    @_serialized
    def human_pause_thread(self, thread_id: str, paused: bool, reason: str | None = None) -> Thread:
        t = self._thread(thread_id)
        if paused:
            return self.set_state(None, thread_id, ThreadState.paused, reason or "paused by observer")
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if t.state != ThreadState.paused:
            return t  # nothing to resume; forcing 'working' here would drop a pending review or question
        target = self._resume_state(t)
        self.store.save_thread(t)  # _resume_state may have restarted the reviewer's answer window
        return self.set_state(None, thread_id, target)

    def _resume_state(self, t: Thread) -> ThreadState:
        """Where a paused thread goes when the observer resumes it: back to the state it was paused in
        when that still holds, so a pending review or an unanswered question isn't dropped."""
        if t.paused_from == ThreadState.waiting_human and self._question_open(t):
            return ThreadState.waiting_human
        return self._unblocked_state(t)

    def _unblocked_state(self, t: Thread) -> ThreadState:
        """Where a thread goes once nothing blocks it (the human answered, or resumed it): a review still
        pending goes back to 'verifying', where the reviewer's to-do list and the router's tick look for it,
        with the reviewer's answer window restarted, since the wait wasn't the reviewer's. Otherwise to its
        owner ('working'), or back to the pool ('open')."""
        v = t.verification
        if v.get("status") == "pending" and v.get("verifier"):
            if v["verifier"] != HUMAN:
                v["requested_at"] = utcnow().isoformat()
            return ThreadState.verifying
        return ThreadState.working if t.owner else ThreadState.open

    def _return_to_review(self, thread_id: str) -> None:
        """The human answered a question asked while a result was under review: the review goes on."""
        t = self._thread(thread_id)
        if t.state in (ThreadState.working, ThreadState.open) and self._unblocked_state(t) == ThreadState.verifying:
            t.state = ThreadState.verifying
            self.store.save_thread(t)

    def _question_open(self, t: Thread) -> bool:
        """True when the latest question to the human has no human message after it."""
        asked = answered = 0
        for m in self.store.thread_messages(t.id, 0, 10_000):
            if m.intent == Intent.ask_human:
                asked = m.seq
            elif m.sender == HUMAN:
                answered = m.seq
        return asked > answered


# ---------------------------------------------------------- token budgets

CLIP_MIN_TOKENS = 50  # payloads at least this large may be replaced by stubs
CLIP_TEXT_CHARS = 200  # prose kept from a clipped message
CLIP_MARK = "..."


def _measured(pack: ContextPack) -> ContextPack:
    pack.tokens_estimate = estimate_tokens(pack.model_dump_json())
    return pack


def _big_payload(env: Envelope) -> bool:
    return estimate_tokens(env.payload) > CLIP_MIN_TOKENS and not env.payload.get("_clipped")


def _long_text(env: Envelope) -> bool:
    # Only text that clipping actually shortens; a clipped text is never clipped again.
    return len(env.text or "") > CLIP_TEXT_CHARS + len(CLIP_MARK)


def _clippable(env: Envelope) -> bool:
    """Whether clipping would make this envelope smaller: a large payload, long prose, or both.
    Results and requests are often written as prose with a small payload."""
    return _big_payload(env) or _long_text(env)


def _bulk(env: Envelope) -> int:
    return estimate_tokens(env.payload) + estimate_tokens(env.text or "")


def _clip(env: Envelope) -> Envelope:
    """Replace a large payload with a stub (keys + size) and cut long text; small payloads stay as they are."""
    update: dict[str, Any] = {}
    if _big_payload(env):
        update["payload"] = {"_clipped": True, "keys": list(env.payload)[:10], "tokens": estimate_tokens(env.payload)}
    if _long_text(env):
        update["text"] = (env.text or "")[:CLIP_TEXT_CHARS] + CLIP_MARK
    return env.model_copy(update=update)


def fit_to_budget(pack: ContextPack, max_tokens: int) -> ContextPack:
    """Shrink a context pack until it fits, cheapest losses first:
    1. clip recent messages: large payloads become stubs (keys + size), long text is cut,
    2. drop the oldest recent messages,
    3. clip open requests and latest results the same way,
    4. drop memory stubs beyond the newest five.
    The thread summary and the open requests themselves are always kept."""
    omitted: dict[str, int] = {}

    def size() -> int:
        return _measured(pack).tokens_estimate

    if size() <= max_tokens:
        return pack
    for d in sorted(pack.recent, key=lambda d: -_bulk(d.envelope)):
        if size() <= max_tokens:
            break
        if not d.clipped and _clippable(d.envelope):
            d.envelope, d.clipped = _clip(d.envelope), True
            omitted["clipped_payloads"] = omitted.get("clipped_payloads", 0) + 1
    while pack.recent and size() > max_tokens:
        pack.recent.pop(0)
        omitted["recent_messages"] = omitted.get("recent_messages", 0) + 1
    for group in (pack.latest_results, pack.open_requests):
        for i, e in enumerate(group):
            if size() <= max_tokens:
                break
            if _clippable(e):
                group[i] = _clip(e)
                omitted["clipped_payloads"] = omitted.get("clipped_payloads", 0) + 1
    while len(pack.memory) > 5 and size() > max_tokens:
        pack.memory.pop()
        omitted["memory_stubs"] = omitted.get("memory_stubs", 0) + 1
    pack.truncated = bool(omitted)
    pack.omitted = omitted
    return _measured(pack)


# ------------------------------------------------------------ state reasons
REASON_CHARS = 500  # a reason is a short note, like a hand-off's (the SDK sends at most 200)


def clip_reason(reason: str | None) -> str | None:
    """A state change's reason, short enough for every system message that quotes it. A longer one made the
    router's "Reassigned to ..." message too long to store after the thread had already moved, so the next
    agent never got the work."""
    if reason is None or len(reason) <= REASON_CHARS:
        return reason
    return reason[: REASON_CHARS - 1] + "…"
