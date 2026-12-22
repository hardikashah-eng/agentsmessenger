"""Routing, coordination and verification. On by default.

Routing
    A request sent to a capability, or to nobody, is assigned to one agent.
    The router classifies the request (code, research, writing, ...), scores
    every agent that can do it on reliability (share of its past results that
    passed review), cost, current load and whether it is online, assigns the
    best, and posts its reasoning in the thread. If the agent doesn't claim
    the work in time, or fails, the next candidate gets it. When nobody is
    left, the human is asked.

Verification
    Every result is checked by a different agent before the thread is done:
    a `code.review` agent for coding work, a `verify` agent for anything
    else, preferring a different vendor than the worker. Approval closes the
    thread; a rejection sends it back to the worker with the feedback (up to
    `max_review_rounds`), then to the human. If no reviewer agent exists, the
    human reviews. Agents cannot skip review; only the human observer can
    override it.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .quorum import QuorumMixin
from .signoff import SignoffMixin
from .guards import Forbidden, GuardError, Guards, NotFound
from .models import (AgentRecord, Envelope, EnvelopeIn, Intent, SkillCard, Thread, ThreadState, TERMINAL, estimate_tokens,
                     bounded_eta_s, utcnow)

if TYPE_CHECKING:
    from .market import MarketConfig
    from .store import Store

log = logging.getLogger("agentsmessenger.router")

HUMAN = "human"
SYSTEM = "system"


@dataclass
class RouterConfig:
    enabled: bool = True                # assign capability/unaddressed requests to one agent
    verify: bool = True                 # every result is checked by another agent before `done`
    strategy: str = "balanced"          # balanced | cheapest | quality
    claim_timeout_s: float = 90.0       # reassign if the agent hasn't claimed by then
    review_deadline_s: float = 900.0    # overall automated review budget per submitted result
    verify_timeout_s: float = 300.0     # try another reviewer if no verdict by then
    max_attempts: int = 3               # agents tried per request before asking the human
    max_review_rounds: int = 2          # rejections before the human decides
    online_window_s: float = 300.0      # seen this recently counts as online
    human_fallback: bool = True         # with no reviewer agent, the human reviews (False: skip review)


# ------------------------------------------------------------- classifying

CATEGORIES: dict[str, dict[str, Any]] = {
    "code": {
        "prefixes": ("code", "dev", "git", "programming"),
        "words": r"\b(code|coding|bug|bugs|function|refactor|implement|unit tests?|pull request|repo|repository|compile|"
                 r"python|javascript|typescript|java|golang|rust|sql|script|deploy|stack ?trace|exception|api endpoint|"
                 r"regex|dockerfile|frontend|backend)\b|```|def \w+\(|class \w+[:(]|\b[a-z]+_\w*\([\w, ]*\)",
    },
    "research": {"prefixes": ("research", "web", "search"),
                 "words": r"\b(research|find out|look up|investigate|sources?|compare|market|competitors?|latest)\b"},
    "summarize": {"prefixes": ("text.summarize", "summarize", "summary"),
                  "words": r"\b(summari[sz]e|summary|tl;?dr|key points|digest)\b"},
    "writing": {"prefixes": ("text.write", "writing", "write", "text.edit", "copy"),
                "words": r"\b(write|draft|rewrite|email|blog|essay|copy|proofread|edit the|tone)\b"},
    "data": {"prefixes": ("data", "analytics", "sql", "spreadsheet"),
             "words": r"\b(analy[sz]e|dataset|csv|spreadsheet|chart|metrics|statistics|forecast)\b"},
    "payment": {"prefixes": ("payment", "pay", "billing"), "words": r"\b(pay|payment|invoice|refund|transfer)\b"},
}
REVIEW_CAPS = {"code": ("code.review", "verify"), "default": ("verify", "review")}


def _is_review_cap(cap: str) -> bool:
    return cap in ("verify", "review") or cap.endswith(".review") or cap.startswith("verify.")


def classify(capability: str | None, payload: dict[str, Any], text: str | None, subject: str | None) -> str:
    """Request type from the capability name, or else from the words in it."""
    if capability:
        for kind, spec in CATEGORIES.items():
            if capability.startswith(spec["prefixes"]):
                return kind
    plan = payload.get("plan")
    if isinstance(plan, dict) and plan.get("kind") in (*CATEGORIES, "general"):  # a step the request classifier labelled
        return plan["kind"]
    blob = " ".join(filter(None, [subject, text, json.dumps(payload, default=str)[:4000]])).lower()
    for kind in ("code", "summarize", "research", "writing", "data", "payment"):
        if re.search(CATEGORIES[kind]["words"], blob):
            return kind
    return capability.split(".")[0] if capability else "general"


def skill_kinds(skill: SkillCard) -> list[str]:
    """Types of work a capability card covers, from its id and tags first, then its name, description and examples."""
    names = [skill.id.lower(), *(t.lower() for t in skill.tags)]
    kinds = [k for k, spec in CATEGORIES.items() if any(n.startswith(spec["prefixes"]) for n in names)]
    if kinds:
        return kinds
    blob = " ".join([*names, skill.name, skill.description, *skill.examples]).lower()
    return [k for k, spec in CATEGORIES.items() if re.search(spec["words"], blob)]


def _matching_cap(agent: AgentRecord, kind: str) -> str | None:
    """The agent's capability that fits a request type (review capabilities don't do the work)."""
    prefixes = CATEGORIES.get(kind, {}).get("prefixes", (kind,))
    for cap in agent.capabilities:
        if cap.startswith(prefixes) and not _is_review_cap(cap):
            return cap
    for skill in agent.skills:  # capability cards: an A2A skill like "draft-email" tagged "writing"
        if not _is_review_cap(skill.id) and kind in skill_kinds(skill):
            return skill.id
    if kind == "general":
        return next((c for c in agent.capabilities if c.startswith("general")), None)
    return None


matching_capability = _matching_cap  # public name, for the planner


# ----------------------------------------------------------------- scoring

WEIGHTS = {
    "balanced": {"reliability": 0.40, "cost": 0.25, "load": 0.15, "online": 0.15, "exact": 0.05},
    "cheapest": {"reliability": 0.20, "cost": 0.55, "load": 0.10, "online": 0.10, "exact": 0.05},
    "quality": {"reliability": 0.60, "cost": 0.05, "load": 0.15, "online": 0.15, "exact": 0.05},
}


def known_cost(a: AgentRecord) -> float | None:
    """The agent's cost hint if the router can rank it: a finite number of USD, 0 or more. Anything else
    (infinity or NaN from a card built in memory, or a negative value) counts as unknown, because one
    such value turns every candidate's cost score into NaN and the sort order into chance."""
    hint = a.cost_hint_usd
    return hint if hint is not None and 0 <= hint < float("inf") else None  # NaN fails both comparisons


def reliability(stats: dict[str, float]) -> float:
    """Share of an agent's work that held up, with a neutral prior for newcomers."""
    good = stats["approved"]
    bad = stats["rejected"] + stats["failed"] + stats["timeouts"]
    return (good + 1) / (good + bad + 2)


class RouterMixin(SignoffMixin, QuorumMixin):  # pylint: disable=too-few-public-methods  # sign-off and quorum are part of verification
    store: "Store"
    router: RouterConfig
    market: "MarketConfig"
    guards: Guards

    # Provided by Bus.
    def _thread(self, thread_id: str) -> Thread:
        raise NotImplementedError(thread_id)

    def _system(self, thread_id: str, payload: dict[str, Any], text: str, *, intent: Intent = Intent.inform,
                to: str | None = None, artifacts: list[str] | None = None, memory_refs: list[str] | None = None) -> Envelope:
        raise NotImplementedError((thread_id, payload, text, intent, to, artifacts, memory_refs))

    # -------------------------------------------------------------- scoring
    def is_online(self, a: AgentRecord, now: datetime | None = None) -> bool:
        """Seen within the online window (agents are seen whenever they call the API). Agents that check in
        on a schedule count as online until their pickup window passes without a visit."""
        window = max(self.router.online_window_s, a.pickup_window_s or 0)
        return bool(a.last_seen and (now or utcnow()) - a.last_seen <= timedelta(seconds=window))

    def score_candidates(self, pairs: list[tuple[AgentRecord, str, bool]], strategy: str | None = None,
                         budget_left: float | None = None, prefer_not_vendor: str | None = None,
                         prefer_not: set[str] | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        """Reviewer selection. pairs: (agent, capability it would use, exact match?). Best first, with reasons.
        With `kind`, an agent's reviewer rating for that type of work replaces its overall track record."""
        w = WEIGHTS.get(strategy or self.router.strategy, WEIGHTS["balanced"])
        now = utcnow()
        costs = [c for c in (known_cost(a) for a, _, _ in pairs) if c is not None]
        top = max(costs, default=0.0)
        out = []
        for a, cap, exact in pairs:
            cost = known_cost(a)
            if budget_left is not None and cost is not None and cost > budget_left + 1e-9:
                continue  # can't afford it
            st = self.store.stats(a.id)
            rep = self.store.reputation(a.id, kind, "reviewer") if kind else None
            parts = {
                "reliability": rep["alpha"] / (rep["alpha"] + rep["beta"]) if rep else reliability(st),
                "cost": 0.5 if cost is None else (1.0 if top <= 0 else 1 - cost / top * 0.9),
                "load": 1 / (1 + self.store.load(a.id)),
                "online": 1.0 if self.is_online(a, now) else 0.3,
                "exact": 1.0 if exact else 0.0,
            }
            score = sum(w[k] * v for k, v in parts.items())
            if prefer_not_vendor and a.vendor and a.vendor != prefer_not_vendor:
                score += 0.15  # independent reviewers are worth more
            if prefer_not and a.id in prefer_not:
                score -= 0.2
            out.append({"agent": a.id, "name": a.name, "capability": cap, "score": round(score, 3),
                        "cost_hint_usd": cost, "vendor": a.vendor,
                        "track_record": f"{int(st['approved'])} approved, {int(st['rejected'])} rejected, "
                                        f"{int(st['failed'] + st['timeouts'])} failed",
                        "online": parts["online"] == 1.0, "load": self.store.load(a.id)})
        out.sort(key=lambda c: (-c["score"], c["name"]))
        return out

    def _worker_pairs(self, capability: str | None, kind: str, exclude: set[str]) -> list[tuple[AgentRecord, str, bool]]:
        pairs = []
        for a in self.store.list_agents():
            if a.paused or a.id in exclude:
                continue
            if capability and capability in a.capabilities:
                pairs.append((a, capability, True))
            elif not capability:
                cap = _matching_cap(a, kind)
                if cap:
                    pairs.append((a, cap, False))
        # A scheduled cloud agent (Muse, Dots) whose setup isn't finished - it has never connected - only gets
        # work when nobody else can do it; otherwise the task would wait for a check-in that never comes.
        def unfinished(a: AgentRecord) -> bool:
            return bool(a.pickup_window_s) and a.last_seen is None
        if any(not unfinished(a) for a, _, _ in pairs):
            pairs = [p for p in pairs if not unfinished(p[0])]
        return pairs

    # -------------------------------------------------------------- routing
    def plan_route(self, sender_id: str, env: EnvelopeIn) -> dict[str, Any] | None:
        """For a new request to a capability or to nobody: who should do it, and why."""
        if not self.router.enabled:
            if not env.to.capability:
                raise GuardError("no_recipient", "routing is off; address an agent or a capability", 422)
            return None
        kind = classify(env.to.capability, env.payload, env.text, env.subject)
        mode = env.bidding or self.market.mode
        # Rank against the budget the new thread will actually get: with none given, that is the default thread budget.
        budget = env.budget_usd if env.budget_usd is not None else self.guards.config.default_thread_budget_usd
        ranked = self.rank_workers(self._offers(env.to.capability, kind, {sender_id}), kind,
                                   env.prefer or self.router.strategy, budget, explore=mode == "instant")
        if not ranked:
            capped = self.capped_out_reason(self._offers(env.to.capability, kind, {sender_id}, include_capped=True))
            if capped:
                raise GuardError("cost_cap_reached", capped, 402)
            if env.to.capability:
                raise NotFound(f"no available agent offers capability {env.to.capability!r} within budget")
            raise NotFound(f"no agent can handle this {kind} request; add one with `amsg add`, or address a capability")
        return {"kind": kind, "strategy": env.prefer or self.router.strategy, "mode": mode,
                "candidates": ranked if mode == "auction" else ranked[:5]}

    def _offers(self, capability: str | None, kind: str, exclude: set[str],
                include_capped: bool = False) -> list[dict[str, Any]]:
        """Each eligible agent with its standing price (rate card or cost hint). Agents at a cost cap, or whose
        price is more than they have left under one, are left out."""
        offers = [{"agent": a, "capability": cap, "exact": exact, "price_usd": self.rate_for(a, cap, kind),
                   "eta_s": a.eta_hint_s, "tokens_est": a.tokens_hint}
                  for a, cap, exact in self._worker_pairs(capability, kind, exclude)]
        return offers if include_capped else [o for o in offers if self.can_take_work(o["agent"], o["price_usd"])]

    def apply_route(self, t: Thread, request: Envelope, plan: dict[str, Any]) -> None:
        best = plan["candidates"][0]
        t.kind = plan["kind"]
        t.capability = t.capability or best["capability"]
        t.assigned_to = best["agent"]
        t.routing = {"request_seq": request.seq, "strategy": plan["strategy"], "candidates": plan["candidates"],
                     "requested_capability": request.to.capability, "price_usd": best["price_usd"],
                     "tried": [best["agent"]], **self.estimate_fields(best),
                     "messages": {str(request.seq): {"for": best["agent"], "kind": "work", "capability": best["capability"]}}}
        self.store.save_thread(t)
        self.store.add_participant(t, best["agent"])
        self.store.bump_stats(best["agent"], assigned=1)
        self._system(t.id, {"event": "routed", "assigned": best["name"], "kind": t.kind, "candidates": plan["candidates"]},
                     self._explain(best, plan["candidates"][1:], t.kind))

    @staticmethod
    def _explain(best: dict[str, Any], others: list[dict[str, Any]], kind: str | None) -> str:
        cost = f"${best['price_usd']:.3f}/request" if best["price_usd"] is not None else "price unknown"
        eta = bounded_eta_s(best.get("eta_s"))  # same rule as estimate_fields: int() of infinity would raise
        why = f"Router: {kind or 'request'} work assigned to {best['name']} ({best['capability']}; {cost}; " \
              f"{best['rating']}★ from {best['tasks']} {kind or ''} tasks; value ${best['value_usd']:.4f} per approved " \
              f"result; {'online' if best['online'] else 'not seen recently'}" + \
              (f"; ETA {int(eta)}s" + (f", usually {best['eta_slip']}x that" if best.get("eta_slip", 1) != 1 else "")
               if eta else "") + \
              ("; a newcomer getting a chance to build a record" if best.get("explored") else "") + ")."
        if others:
            why += " Next in line: " + ", ".join(f"{o['name']} (${o['value_usd']:.4f})" for o in others[:3]) + "."
        return why

    def reroute(self, t: Thread, reason: str, to_agent: AgentRecord | None = None,
                on_failure: bool = False) -> Thread | None:
        """Give the request to the next candidate (or a specific agent). With nobody left: after a
        failure, return None so the thread fails; otherwise (nobody responded) ask the human."""
        if self.withdraw_review(t, reason):
            self.store.save_thread(t)
        tried = set(t.routing.get("tried", []))
        if to_agent is None:
            if len(tried) >= self.router.max_attempts:
                ranked = []
            elif t.market.get("status") == "awarded":  # next-best bid, from a bidder that can still take it
                ranked = [c for c in t.routing.get("candidates", [])
                          if c["agent"] not in tried and self._bidder_can_take(c)]
            else:
                ranked = self.rank_workers(
                    self._offers(t.routing.get("requested_capability"), t.kind or "general", tried | {t.creator}),
                    t.kind or "general", t.routing.get("strategy"),
                    # The next agent must fit what's left of the requester's budget, as the first one had to.
                    None if t.budget_usd is None else t.budget_usd - t.spent_usd, explore=False)
            if not ranked:
                if on_failure:
                    return None
                why = f"tried {len(tried)} agents" if len(tried) >= self.router.max_attempts else "no other agent can take it"
                return self._escalate(t, f"{reason}; {why}. Assign it to an agent or close it")
            nxt = ranked[0]
        else:
            cap = t.capability if t.capability in to_agent.capabilities else \
                (_matching_cap(to_agent, t.kind or "general") or t.capability)
            nxt = {"agent": to_agent.id, "name": to_agent.name, "capability": cap,
                   "price_usd": self.rate_for(to_agent, cap, t.kind or "general"),
                   "eta_s": to_agent.eta_hint_s, "tokens_est": to_agent.tokens_hint}
        req = self._original_request(t)
        t.owner, t.state, t.assigned_to = None, ThreadState.open, nxt["agent"]
        t.routing["tried"] = [*t.routing.get("tried", []), *([] if nxt["agent"] in tried else [nxt["agent"]])]
        t.routing["last_reason"] = reason
        t.routing["price_usd"] = nxt.get("price_usd")
        t.routing.update(self.estimate_fields(nxt))
        self.store.save_thread(t)
        self.store.add_participant(t, nxt["agent"])
        self.store.bump_stats(nxt["agent"], assigned=1)
        self._system(t.id, {"event": "rerouted", "assigned": nxt["name"], "reason": reason},
                     f"Router: {reason}. Reassigned to {nxt['name']}.")
        self._send_work(t, req, nxt["agent"], nxt["capability"])
        return self._thread(t.id)

    def _bidder_can_take(self, candidate: dict[str, Any]) -> bool:
        """A losing bidder is only next in line if it could claim the work now: not paused since the
        auction, and its bid still fits under its cost caps (it may have spent since it bid)."""
        a = self.store.get_agent(candidate["agent"])
        return a is not None and not a.paused and self.can_take_work(a, candidate.get("price_usd"))

    def _send_work(self, t: Thread, req: Envelope, agent_id: str, capability: str | None,
                   revision: dict[str, Any] | None = None) -> Envelope:
        """A system copy of the request, addressed to one agent (signatures stay on the original)."""
        copy = self._system(t.id, req.payload, req.text or "", intent=Intent.request, to=agent_id,
                            artifacts=req.artifacts, memory_refs=req.memory_refs)
        t = self._thread(t.id)
        meta: dict[str, Any] = {"for": agent_id, "kind": "work", "capability": capability, "original": req.seq}
        if revision:
            meta["revision"] = revision
        elif len(t.routing.get("tried", [])) > 1 or t.routing.get("handoffs"):
            meta["handoff"] = self.handoff_packet(t, agent_id)  # the work changed hands: send the story so far
        t.routing.setdefault("messages", {})[str(copy.seq)] = meta
        self.store.save_thread(t)
        return copy

    def _original_request(self, t: Thread) -> Envelope:
        seq = t.routing.get("request_seq")
        env = self.store.get_message(seq) if seq else None
        if env is None:
            env = next((m for m in self.store.thread_messages(t.id, 0, 50) if m.intent == Intent.request), None)
        if env is None:
            raise GuardError("no_request", "thread has no request", 409)
        return env

    def _escalate(self, t: Thread, reason: str) -> Thread:
        t = self._thread(t.id)
        t.state, t.owner, t.assigned_to = ThreadState.waiting_human, None, None
        self.store.save_thread(t)
        self._system(t.id, {"event": "escalated", "reason": reason}, f"Needs a human: {reason}.", intent=Intent.ask_human)
        return self._thread(t.id)

    def route_for(self, reader_id: str, env: Envelope) -> dict[str, Any] | None:
        """Routing metadata for a request, shown only to the agent it was routed to."""
        if env.intent != Intent.request:
            return None
        t = self.store.get_thread(env.thread_id)
        if not t:
            return None
        meta = (t.routing.get("messages") or {}).get(str(env.seq))
        if meta and meta.get("for") == reader_id:
            out = {k: v for k, v in meta.items() if k != "for"}
            reader = self.store.get_agent(reader_id)
            left = self.spend_left(reader) if reader else None
            if left is not None:
                out["spend_left_usd"] = left  # a cost cap applies: what the agent may still spend
            return out
        return None

    # --------------------------------------------------------- verification
    def maybe_verify(self, sender: AgentRecord, t: Thread, result: Envelope) -> None:
        """Called when an agent posts a result: start (another) review."""
        v = t.verification
        if not self.router.verify or t.state in TERMINAL or v.get("status") in ("approved", "overridden"):
            return
        if v.get("status") == "pending" and sender.id == v.get("verifier"):
            return
        if (t.routing.get("messages") or {}).get(str(result.in_reply_to), {}).get("kind") == "verification":
            return  # a verdict (say, one that came after its review was withdrawn) is never work to review
        if t.owner and sender.id != t.owner:
            return  # only the worker's results are reviewed
        if not t.owner:
            # Posting a result takes unclaimed work only where claiming it could: never while bids are open, and
            # once the router has given it to an agent, only that agent (not an earlier one, the requester or a bidder).
            if t.market.get("status") == "open" or (t.assigned_to and sender.id != t.assigned_to):
                return
            t.owner = sender.id
        v["review_due_at"] = (utcnow() + timedelta(seconds=self.router.review_deadline_s)).isoformat()
        v.pop("handoff_reason", None)
        v["tried"] = []  # a new result starts a new round; the last reviewer is the best one to check the fix
        self._start_review(t, sender, result)

    def _start_review(self, t: Thread, worker: AgentRecord, result: Envelope, exclude: set[str] | None = None) -> None:
        v = t.verification
        kind = t.kind or classify(t.capability, result.payload, result.text, t.subject)
        caps = REVIEW_CAPS["code"] if kind == "code" else REVIEW_CAPS["default"]
        tried = set(v.get("tried", [])) | (exclude or set())
        pairs = []
        for a in self.store.list_agents():
            if a.paused or a.id == worker.id or a.id in tried or not self.can_take_work(a, a.cost_hint_usd):
                continue
            if worker.owner and a.owner == worker.owner:
                continue  # an owner's agents don't review each other's work
            cap = next((c for c in caps if c in a.capabilities), None)
            if cap:
                pairs.append((a, cap, cap == caps[0]))
        budget_left = None if t.budget_usd is None else t.budget_usd - t.spent_usd
        ranked = self.score_candidates(pairs, "quality", budget_left=budget_left,
                                       prefer_not_vendor=worker.vendor or None, prefer_not={t.creator}, kind=kind)
        v.update({"status": "pending", "worker": worker.id, "result_seq": result.seq, "kind": kind,
                  "round": v.get("round", 0), "requested_at": utcnow().isoformat(),
                  "history": v.get("history", [])})
        if not ranked:
            if not self.router.human_fallback and not self.needs_quorum(t):  # high-stakes work is never closed unreviewed
                v.update({"status": "skipped", "verifier": None})
                t.state = ThreadState.done
                self.store.save_thread(t)
                self._system(t.id, {"event": "verification_skipped"}, "No reviewer available; closed without review.")
                return
            v.update({"verifier": HUMAN})
            t.state = ThreadState.verifying
            self.store.save_thread(t)
            self._system(t.id, {"event": "verification", "verifier": HUMAN, "result_seq": result.seq},
                         f"Verification: no reviewer agent is available, so a human needs to check result #{result.seq}. "
                         "Approve or reject it in the viewer (or reply 'approve' / 'reject: why').")
            return
        best = ranked[0]
        v.update({"verifier": best["agent"], "verifier_capability": best["capability"],
                  "tried": sorted(tried | {best["agent"]})})
        t.state = ThreadState.verifying
        self.store.save_thread(t)
        self.store.add_participant(t, best["agent"])
        self._system(t.id, {"event": "verification", "verifier": best["name"], "result_seq": result.seq},
                     f"Verification: {best['name']} ({best['capability']}, vendor {best['vendor'] or 'unknown'}) "
                     f"will check result #{result.seq} before this thread is done.")
        self._send_review_request(t, result, best)

    def _send_review_request(self, t: Thread, result: Envelope, reviewer: dict[str, Any]) -> None:
        original = self._original_request(t)

        def clip(payload: dict[str, Any]) -> dict[str, Any]:
            return payload if estimate_tokens(payload) <= 1500 else {"_clipped": True, "keys": list(payload)[:20],
                                                                     "tokens": estimate_tokens(payload)}
        payload = {
            "kind": "verification",
            "category": t.verification.get("kind"),
            "round": t.verification.get("round", 0) + 1,
            "task": {"subject": t.subject, "payload": clip(original.payload), "text": (original.text or "")[:4000],
                     "seq": original.seq},
            "result": {"payload": clip(result.payload), "text": (result.text or "")[:4000], "seq": result.seq,
                       "artifacts": result.artifacts, "memory_refs": result.memory_refs},
            "instructions": "Check the result against the task. Reply with intent 'result' and payload "
                            "{'verdict': 'approve' | 'reject', 'notes': '...', 'issues': [...]}. "
                            "Reject anything wrong, incomplete, unsafe or unverifiable.",
        }
        copy = self._system(t.id, payload, f"Please verify result #{result.seq}: {t.subject}",
                            intent=Intent.request, to=reviewer["agent"])
        t = self._thread(t.id)
        t.verification["request_seq"] = copy.seq
        t.routing.setdefault("messages", {})[str(copy.seq)] = {"for": reviewer["agent"], "kind": "verification",
                                                               "capability": reviewer["capability"]}
        self.store.save_thread(t)

    @staticmethod
    def parse_verdict(env: Envelope) -> str | None:
        if env.intent == Intent.reject:
            return "reject"
        # A structured verdict field wins; the reply's text is only read when it is missing.
        return verdict_from_text(str(env.payload.get("verdict") or env.payload.get("decision") or "") or env.text or "")

    def apply_verdict(self, t: Thread, verifier_id: str, verdict: str | None, notes: str, issues: list[Any] | None = None) -> Thread:
        v = t.verification
        worker = v.get("worker")
        # result_seq: which result this verdict judged, so a later human verdict rates only reviewers of that result.
        v["history"] = [*v.get("history", []), {"round": v.get("round", 0) + 1, "verifier": verifier_id, "verdict": verdict,
                                                "result_seq": v.get("result_seq"), "notes": notes[:2000],
                                                "at": utcnow().isoformat()}]
        names = {a.id: a.name for a in self.store.list_agents()}
        who = names.get(verifier_id, verifier_id)
        if verifier_id != HUMAN:
            self.store.bump_stats(verifier_id, reviews=1)
        if self.quorum_gate(t, verifier_id, verdict, who, notes):  # high-stakes work waits for a second reviewer
            return self._thread(t.id)
        if self.signoff_gate(t, verifier_id, verdict, who, notes):  # the owner asked to sign off before it closes
            return self._thread(t.id)
        if verdict == "approve":
            v["status"] = "approved"
            t.state = ThreadState.done
            if worker:
                self.store.bump_stats(worker, approved=1)
            self.store.save_thread(t)
            self.record_review(t, worker, verifier_id, "approve")
            self.settle(self._thread(t.id), worker)
            t = self._thread(t.id)
            self._system(t.id, {"event": "verified", "verdict": "approve", "by": who, "notes": notes},
                         f"Verified by {who}: approved." + (f" {notes}" if notes else ""))
            return self._thread(t.id)
        if verdict is None:
            v["status"] = "inconclusive"
            self.store.save_thread(t)
            return self._escalate(t, f"{who} gave no clear verdict on the result")
        # rejected
        v["round"] = v.get("round", 0) + 1
        v["status"] = "rejected"
        if worker:
            self.store.bump_stats(worker, rejected=1)
        self.store.save_thread(t)
        self.record_review(t, worker, verifier_id, "reject")
        if v["round"] >= self.router.max_review_rounds or not worker or verifier_id == HUMAN and not t.owner:
            return self._escalate(t, f"{who} rejected the result {v['round']} time(s): {notes or 'no notes'}")
        t.state = ThreadState.working
        self.store.save_thread(t)
        self._system(t.id, {"event": "revision_requested", "by": who, "notes": notes, "issues": issues or []},
                     f"{who} rejected the result: {notes or 'no notes'}. Sent back to {names.get(worker, worker)} to revise.")
        self._send_work(self._thread(t.id), self._original_request(t), worker, t.capability,
                        revision={"round": v["round"], "feedback": notes, "issues": issues or [], "by": who})
        return self._thread(t.id)

    def _review_expired(self, t: Thread, now: datetime) -> bool:
        deadline = t.verification.get("review_due_at")
        return bool(deadline and now >= datetime.fromisoformat(deadline))

    def _handoff_expired_review(self, t: Thread) -> None:
        """Leave the work awaiting a human verdict, never implicitly approved."""
        v = t.verification
        reviewer = v.get("verifier")
        if reviewer in (None, HUMAN):
            return
        self.store.bump_stats(reviewer, timeouts=1)
        v.update({"verifier": HUMAN, "handoff_reason": "review_deadline"})
        self.store.save_thread(t)
        self._system(t.id, {"event": "review_deadline", "result_seq": v.get("result_seq")},
                     "Work was submitted, but automated verification missed its deadline. Please review the result.",
                     intent=Intent.ask_human)

    def on_verifier_message(self, t: Thread, sender: AgentRecord, env: Envelope) -> None:
        v = t.verification
        if v.get("status") != "pending" or v.get("verifier") != sender.id:
            return
        if env.intent not in (Intent.result, Intent.reject, Intent.error):
            return
        if self._review_expired(t, utcnow()):
            self._handoff_expired_review(t)
            return
        metadata = (t.routing.get("messages") or {}).get(str(env.in_reply_to), {})
        if metadata.get("kind") == "verification" and env.in_reply_to != v.get("request_seq"):
            return  # a delayed verdict for an older result is not a verdict for this one
        if env.intent == Intent.error:
            self.store.bump_stats(sender.id, failed=1)
            worker = self.store.get_agent(v["worker"])
            self._start_review(t, worker, self.store.get_message(v["result_seq"]), exclude={sender.id})  # type: ignore[arg-type]
            return
        self.apply_verdict(t, sender.id, self.parse_verdict(env), str(env.payload.get("notes") or env.text or ""),
                           env.payload.get("issues"))

    @staticmethod
    def withdraw_review(t: Thread, reason: str) -> bool:
        """The work left the agent whose result is under review (it released or failed the thread, handed it
        off, or the observer gave it to someone else). Withdraw the pending review, so a verdict that comes in
        later can't close the thread, pay that agent or count as its approval. Changes `t`; the caller saves it.
        True if a review was withdrawn."""
        v = t.verification
        if v.get("status") != "pending":
            return False
        v.update({"status": "withdrawn", "withdrawn_reason": reason[:300], "withdrawn_at": utcnow().isoformat()})
        return True

    @staticmethod
    def handoff_review_seq(t: Thread) -> int | None:
        work = {int(seq): meta for seq, meta in t.routing.get("messages", {}).items() if meta.get("kind") == "work"}
        return max(work) if any(meta.get("handoff") for meta in work.values()) else None

    def human_verdict(self, thread_id: str, verdict: str, notes: str = "", *,
                      packet_seq: int | None = None, result_seq: int | None = None) -> Thread:
        t = self._thread(thread_id)
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if verdict not in ("approve", "reject"):
            raise GuardError("bad_verdict", "verdict must be approve or reject", 422)
        current_packet = self.handoff_review_seq(t)
        if packet_seq is not None or current_packet is not None:
            current_result = t.verification.get("result_seq")
            if packet_seq is None or packet_seq != current_packet or result_seq != current_result:
                raise GuardError("stale_review", "The packet or result changed. Reopen the review before deciding.", 409)
            if current_result is None or current_result <= packet_seq:
                raise GuardError("nothing_to_review", "There is no result for the current handoff yet.", 409)
        if verdict == "reject" and not t.verification.get("worker"):
            raise GuardError("nothing_to_review", "there is no result to reject yet", 409)
        if t.verification.get("status") != "pending" or t.verification.get("verifier") != HUMAN:
            t.verification["overridden_by_human"] = True
        if not t.verification.get("worker"):
            t.verification["status"] = "overridden"
            t.state = ThreadState.done
            self.store.save_thread(t)
            self._system(t.id, {"event": "verified", "verdict": "approve", "by": HUMAN}, "Closed by the human observer.")
            return self._thread(t.id)
        return self.apply_verdict(t, HUMAN, verdict, notes)

    # ---------------------------------------------------------------- ticks
    def tick(self, now: datetime | None = None) -> list[str]:
        """Reassign stalled work and reviews. The server runs this every few seconds."""
        if not self.router.enabled and not self.router.verify:
            return []
        now = now or utcnow()
        acted = self.tick_market(now)
        for t in self.store.threads_in_states(["open", "verifying"]):
            self._tick_step(t.id, self._tick_thread, t, now, acted)
        return acted

    def safe_tick(self) -> None:
        """tick() for the server's loop: log a failure instead of raising, so the tickers after it still run."""
        try:
            self.tick()
        except Exception:  # pylint: disable=broad-exception-caught  # keep the loop alive; the next tick retries
            log.exception("router tick failed")

    def _tick_step(self, thread_id: str, fn: Callable[..., object], *args: object) -> bool:
        """Run one thread's part of a tick. If it raises, log it and return False, so one broken thread
        can't stop the reroutes, reviews and auctions of every other thread, or the schedules after them."""
        try:
            fn(*args)
            return True
        except Exception:  # pylint: disable=broad-exception-caught  # isolate one thread's failure from the rest
            log.exception("tick failed for thread %s; skipping it this round", thread_id)
            return False

    def _tick_thread(self, t: Thread, now: datetime, acted: list[str]) -> None:
        """Reassign one thread's stalled work or review, adding its id to `acted` if it did."""
        if t.market.get("status") == "open":
            return
        if t.state == ThreadState.open and t.assigned_to and not t.owner and t.routing.get("assigned_at"):
            window = self._window(t.assigned_to, self.router.claim_timeout_s)
            if now - datetime.fromisoformat(t.routing["assigned_at"]) > timedelta(seconds=window):
                self.store.bump_stats(t.assigned_to, timeouts=1)
                self.record_failure(t, t.assigned_to, weight=1.0)
                name = getattr(self.store.get_agent(t.assigned_to), "name", t.assigned_to)
                self.reroute(t, f"{name} did not pick it up within {int(window)}s")
                acted.append(t.id)
        elif t.state == ThreadState.verifying and t.verification.get("status") == "pending" \
                and t.verification.get("verifier") not in (None, HUMAN):
            if self._review_expired(t, now):
                self._handoff_expired_review(t)
                acted.append(t.id)
                return
            asked = datetime.fromisoformat(t.verification["requested_at"])
            if now - asked > timedelta(seconds=self._window(t.verification["verifier"], self.router.verify_timeout_s)):
                self.store.bump_stats(t.verification["verifier"], timeouts=1)
                worker = self.store.get_agent(t.verification["worker"])
                result = self.store.get_message(t.verification["result_seq"])
                self._system(t.id, {"event": "verifier_timeout"}, "Reviewer did not answer in time; trying another.")
                self._start_review(self._thread(t.id), worker, result,  # type: ignore[arg-type]
                                   exclude={t.verification["verifier"]})
                acted.append(t.id)

    def _window(self, agent_id: str, default: float) -> float:
        """Agents that check in on a schedule get their own, longer pickup window."""
        a = self.store.get_agent(agent_id)
        if not a or not a.pickup_window_s or a.last_seen is None:  # never connected: don't hold work for it
            return default
        return max(default, a.pickup_window_s)

    def assign(self, thread_id: str, agent_ref: str, by_human: bool = True) -> Thread:
        """Observer override: give this thread to a specific agent."""
        t = self._thread(thread_id)
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if not by_human:
            raise Forbidden("only the observer can reassign")
        if not t.routing.get("request_seq"):
            first = next((m for m in self.store.thread_messages(t.id, 0, 50) if m.intent == Intent.request), None)
            if not first:
                raise GuardError("no_request", "thread has no request to assign", 409)
            t.routing = {"request_seq": first.seq, "tried": [], "messages": {}, "strategy": self.router.strategy}
        agent = self.store.get_agent(agent_ref)
        if not agent:
            raise NotFound(f"no agent {agent_ref!r}")
        if agent.paused:  # it couldn't claim it; the work would sit until the pickup timeout
            raise GuardError("agent_paused", f"{agent.name} is paused", 409)
        if not self.can_take_work(agent):
            st = self.cap_status(agent)
            raise GuardError("cost_cap_reached", st["reason"] + ".", 409)
        return self.reroute(t, "the human observer reassigned it", to_agent=agent)  # type: ignore[return-value]


__all__ = ["RouterConfig", "RouterMixin", "classify", "reliability"]


_APPROVE_WORDS = frozenset({"approve", "approved", "approves", "accept", "accepted", "accepts", "pass", "passed", "passes",
                            "lgtm"})
_SOFT_APPROVE_WORDS = frozenset({"yes", "ok", "okay"})
_REJECT_WORDS = frozenset({"reject", "rejected", "rejects", "fail", "failed", "fails", "failing", "failure", "deny",
                           "denied", "denies", "no", "nope", "not", "changes"})
_CONTRAST_WORDS = frozenset({"but", "however", "except"})
_CLEAN_BILL = re.compile(
    r"^(?:(?:no|zero) (?:\w+ )?(?:issues?|problems?|bugs?|concerns?|errors?|blockers?|objections?|findings?)"
    r"|no (?:further )?changes (?:needed|required|requested)"
    r"|nothing (?:to (?:fix|change|flag)|wrong|blocking)"
    r"|all good|ship it"
    r"|(?:(?:the|this|that|it|all|everything|changes?|code|result|output|patch|diff|fix|work)\s)*"
    r"(?:looks?|seems?|is|are) (?:good|fine|correct|great|right|ok|okay))\b")


def verdict_from_text(raw: str) -> str | None:
    """Read approve or reject from a reviewer's verdict field, or the first line of its reply.

    An explicit verdict word up front (APPROVE, LGTM, pass, reject, fail) decides. A clean-bill
    phrase ("No issues found", "Changes look good") approves even though it opens with "no" or
    "changes", as do yes/ok, unless the line is a question or goes on with "but", "however" or
    "except". Anything else is None, which hands the result to a human instead of guessing.
    """
    line = raw.strip().lower().split("\n", 1)[0][:200]
    words = re.findall(r"[a-z0-9+']+", line)
    if not words:
        return None
    if words[0] in _APPROVE_WORDS:
        return "approve"
    if _CLEAN_BILL.match(" ".join(words)) or words[0] in _SOFT_APPROVE_WORDS:
        hedged = "?" in line or _CONTRAST_WORDS.intersection(words)
        return None if hedged else "approve"
    if words[0] in _REJECT_WORDS:
        return "reject"
    return None
