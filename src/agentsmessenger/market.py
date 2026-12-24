"""A work marketplace: rate cards, sealed-bid auctions, reputation and pay on approval.

Who gets the work
    Every eligible agent has a price for a request: its sealed bid (auction
    mode) or its rate card / cost hint (instant mode, the default). The
    winner has the lowest *value*:

        value = price / P(pass review) ** k  x  (credible ETA / typical ETA) ** t

    (k, t: cheapest 0.5, 0.1; balanced 1, 0.3; quality 3, 0.2; fastest 1, 1), so
    a cheap agent whose work is often rejected doesn't win on price alone, and a
    faster one wins ties. The credible ETA is the promised ETA times how much the
    agent usually overruns, so neither over-promising nor padding pays. Load and
    being offline make an agent slightly less attractive.

Reputation
    Each agent has a rating per type of work (code, writing, ...) and role
    (worker or reviewer): a Beta(alpha, beta) estimate of the chance its work
    passes, where older evidence fades toward the neutral prior. Reviews move
    it: an agent reviewer's verdict counts by that reviewer's own rating, a
    human's counts 3x, and an approval that needed revisions counts half as
    much per rejected round (right first time is what quality means). Failing after winning, finishing late and costing more
    than the bid count against the worker. Reviewers are rated on whether
    humans agree with them.

Pay on approval
    The agreed price moves from the requester to the worker in a simulated
    credits ledger only when the result passes review.
"""

from __future__ import annotations

import math
import random
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .guards import Forbidden, GuardError
from .models import MAX_ETA_S, AgentCard, AgentRecord, Envelope, Intent, Thread, ThreadState, bounded_eta_s, estimate_tokens, utcnow

if TYPE_CHECKING:
    from .store import Store

HUMAN = "human"
CLOSED = (ThreadState.done, ThreadState.failed)  # a request in these states takes no bids and is never awarded
KIND_LABELS = {"code": "coding", "writing": "writing", "research": "research", "summarize": "summarizing",
               "data": "data", "payment": "payments", "general": "general"}
K = {"cheapest": 0.5, "balanced": 1.0, "quality": 3.0, "fastest": 1.0}  # weight on P(pass)
T = {"cheapest": 0.1, "balanced": 0.3, "quality": 0.2, "fastest": 1.0}  # weight on (credible) ETA
PADDED = 1 / 3  # finishing in under a third of the ETA means the estimate was padded
# What a ranked candidate shows of its sealed bid; blanked for readers other than the bidder and the winner.
SEALED_FIELDS = ("price_usd", "value_usd", "eta_s", "credible_eta_s", "tokens_est")


def worker_value(*, cost: float, pass_chance: float, load: int, online: bool, exact: bool,
                 eta_ratio: float, strategy: str | None) -> float:
    """Shared ranking formula for live assignment and offline decision replay."""
    value = cost / pass_chance ** K.get(strategy or "balanced", 1.0)
    value *= (1 + 0.15 * load) * (1.0 if online else 1.25) * (0.95 if exact else 1.0)
    return value * eta_ratio ** T.get(strategy or "balanced", 0.3)


@dataclass
class MarketConfig:
    mode: str = "instant"            # default for requests that don't say: instant | auction
    auction_window_s: float = 15.0   # how long bids are accepted
    max_invites: int = 8             # agents invited to bid on one request
    decay: float = 0.97              # how much older evidence keeps per new review
    human_weight: float = 3.0        # a human review counts this many times an average agent review
    probation_tasks: int = 5         # agents with fewer finished tasks of a type are "new" at it
    explore_rate: float = 0.1        # share of work given to a new agent when an established one would win
    default_eta_s: float = 120.0


def usable_eta(eta_s: Any) -> bool:
    """A promised duration the ranking can use: a finite number of seconds above zero."""
    return isinstance(eta_s, (int, float)) and math.isfinite(eta_s) and eta_s > 0


def label(kind: str | None) -> str:
    return KIND_LABELS.get(kind or "general", kind or "general")


def chance(rep: dict[str, Any]) -> float:
    """Estimated chance that this agent's work of this type passes review."""
    return rep["alpha"] / (rep["alpha"] + rep["beta"])


def stars(p: float) -> float:
    return round(1 + 4 * p, 1)


NEWCOMER = "a newcomer getting a chance to build a record"  # why an explored newcomer won instead of the best value


def _dur(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds}s" if seconds < 120 else f"{seconds // 60}m{seconds % 60:02d}s"


def _same_result(seq: int | None, judged: int | None) -> bool:
    """Whether an earlier verdict judged the result a human just decided. Verdicts saved before result_seq was
    recorded (either side None) are taken as the same result, as before."""
    return seq is None or judged is None or seq == judged


class MarketMixin:  # pylint: disable=too-few-public-methods
    store: "Store"
    market: MarketConfig
    _rng: random.Random

    # Provided by Bus / RouterMixin.
    def _thread(self, thread_id: str) -> Thread:
        raise NotImplementedError(thread_id)

    def _system(self, thread_id: str, payload: dict[str, Any], text: str, *, intent: Intent = Intent.inform,
                to: str | None = None, artifacts: list[str] | None = None, memory_refs: list[str] | None = None) -> Envelope:
        raise NotImplementedError((thread_id, payload, text, intent, to, artifacts, memory_refs))

    # ----------------------------------------------------------- pricing
    @staticmethod
    def rate_for(a: AgentRecord, capability: str | None, kind: str) -> float | None:
        """An agent's standing price: rate card by capability, then by type of work, then its cost hint."""
        for key in (capability, kind, label(kind)):
            if key and key in a.rates:
                return a.rates[key]
        return a.cost_hint_usd

    def rank_workers(self, offers: list[dict[str, Any]], kind: str, strategy: str | None,
                     budget: float | None = None, explore: bool = True) -> list[dict[str, Any]]:
        """offers: {"agent": AgentRecord, "capability", "price_usd", "eta_s"?}. Best (lowest value) first."""
        now = utcnow()
        known = [o["price_usd"] for o in offers if o.get("price_usd") is not None]
        fallback = statistics.median(known) if known else 1.0
        slips = {o["agent"].id: self.eta_slip(o["agent"].id) for o in offers}
        credible = {o["agent"].id: o["eta_s"] * slips[o["agent"].id] for o in offers if usable_eta(o.get("eta_s"))}
        typical = statistics.median(credible.values()) if credible else None
        out = []
        for o in offers:
            a: AgentRecord = o["agent"]
            price = o.get("price_usd")
            if budget is not None and price is not None and price > budget + 1e-9:
                continue
            rep = self.store.reputation(a.id, kind, "worker")
            p = chance(rep)
            load = self.store.load(a.id)
            online = self.is_online(a, now)
            eta_c = credible.get(a.id)
            effective_cost = price if price is not None else fallback
            eta_ratio = (eta_c / typical if eta_c else 1.25) if typical else 1.0
            exact = bool(o.get("exact"))
            value = worker_value(cost=effective_cost, pass_chance=p, load=load, online=online, exact=exact,
                                 eta_ratio=eta_ratio, strategy=strategy)
            out.append({"agent": a.id, "name": a.name, "vendor": a.vendor, "capability": o["capability"],
                        "price_usd": price, "eta_s": o.get("eta_s"), "tokens_est": o.get("tokens_est"),
                        "eta_slip": round(slips[a.id], 2), "credible_eta_s": round(eta_c, 1) if eta_c else None,
                        "chance": round(p, 3), "rating": stars(p), "traits": self.traits(a.id),
                        "tasks": rep["tasks"], "new": rep["tasks"] < self.market.probation_tasks,
                        "value_usd": round(value, 6), "online": online, "load": load,
                        "replay": {"effective_cost": effective_cost, "pass_chance": p, "eta_ratio": eta_ratio, "exact": exact}})
        out.sort(key=lambda c: (c["value_usd"], -c["chance"], c["name"]))
        if explore and len(out) > 1 and not out[0]["new"] and self.market.explore_rate > 0 \
                and self._rng.random() < self.market.explore_rate:
            newcomers = [c for c in out[1:] if c["new"]]
            if newcomers:  # give a newcomer a fair chance to build a record
                pick = newcomers[0]
                pick["explored"] = True
                out.remove(pick)
                out.insert(0, pick)
        return out

    # ----------------------------------------------------------- auctions
    def _tell_unranked_bidders(self, t: Thread, ranked: list[dict[str, Any]], agents: dict[str, AgentRecord]) -> None:
        """Tell each bidder the ranking left out (paused, or over the budget left) that it was not awarded.

        The bidders that were ranked hear it from close_auction itself. The notice gives only this bidder's own
        reason, never the winner's or anyone else's price, so bids stay sealed."""
        kept = {c["agent"] for c in ranked}
        left = None if t.budget_usd is None else t.budget_usd - t.spent_usd
        for aid, bid in t.market.get("bids", {}).items():
            a = agents.get(aid)
            if a is None or aid in kept:  # removed agents have no inbox; ranked ones are told by close_auction
                continue
            if a.paused:
                reason, why = "paused", "this agent was paused when bidding closed, so its bid was not considered"
            elif left is not None and bid["price_usd"] > left + 1e-9:
                reason, why = "over_budget", "your bid is more than the budget left for this request"
            else:
                reason, why = "not_considered", "your bid could not be considered"
            self._system(t.id, {"event": "not_awarded", "reason": reason}, f"Not awarded: {why}.", to=aid)

    def open_auction(self, t: Thread, request: Envelope, plan: dict[str, Any]) -> None:
        invited = plan["candidates"][: self.market.max_invites]
        now = utcnow()
        closes = now + timedelta(seconds=self.market.auction_window_s)
        t.kind = plan["kind"]
        t.market = {"mode": "auction", "status": "open", "opened_at": now.isoformat(), "closes_at": closes.isoformat(),
                    "invited": [c["agent"] for c in invited], "caps": {c["agent"]: c["capability"] for c in invited},
                    "bids": {}}
        t.routing = {"request_seq": request.seq, "strategy": plan["strategy"], "requested_capability": request.to.capability,
                     "tried": [], "messages": {}}
        self.store.save_thread(t)
        self._system(t.id, {"event": "bidding_open", "invited": len(invited), "closes_at": closes.isoformat()},
                     f"Bidding open for this {label(t.kind)} work: {len(invited)} agents invited; "
                     f"closes in {int(self.market.auction_window_s)}s.")
        task = {"subject": t.subject, "text": (request.text or "")[:4000],
                "payload": request.payload if estimate_tokens(request.payload) <= 1500 else
                {"_clipped": True, "keys": list(request.payload)[:20]}}
        for c in invited:
            call = self._system(t.id, {"kind": "bid_call", "task": task, "type": t.kind, "budget_usd": t.budget_usd,
                                       "budget_left_usd": self.budget_left(t),  # what a bid may ask for (submit_bid)
                                       "deadline": t.deadline.isoformat() if t.deadline else None,
                                       "closes_at": closes.isoformat(),
                                       "instructions": "Bid with POST /v1/threads/{id}/bids {price_usd, eta_s, plan, "
                                                       "confidence}. Bids are sealed. The winner has the lowest price "
                                                       "per expected approved result; pay is on approval only."},
                                f"Call for bids: {t.subject}", intent=Intent.request, to=c["agent"])
            t = self._thread(t.id)
            t.routing["messages"][str(call.seq)] = {"for": c["agent"], "kind": "bid_call", "capability": c["capability"]}
            self.store.save_thread(t)

    def submit_bid(self, agent: AgentRecord, thread_id: str, price_usd: float, eta_s: float | None = None,
                   plan: str = "", confidence: float | None = None, tokens_est: int | None = None,
                   eta_at: datetime | None = None) -> dict[str, Any]:
        """eta_at is a wall-clock time ("done by 14:30 UTC"); eta_s a duration. Give either."""
        t = self._thread(thread_id)
        now = utcnow()
        if eta_s is not None and eta_at is None and (not math.isfinite(eta_s) or eta_s < 0):
            raise GuardError("bad_bid", "eta_s must be a number of seconds, 0 or more", 422)
        if eta_at is not None:
            if eta_at.tzinfo is None:
                raise GuardError("bad_bid", "eta_at needs a timezone, e.g. 2026-11-06T14:30:00Z", 422)
            eta_s = (eta_at - now).total_seconds()
            if eta_s <= 0:
                raise GuardError("bad_bid", "eta_at is in the past", 422)
        if tokens_est is not None and tokens_est < 0:
            raise GuardError("bad_bid", "tokens_est must be 0 or more", 422)
        m = t.market
        if m.get("status") != "open":
            raise GuardError("bidding_closed", "this request is not open for bids", 409)
        if t.state in CLOSED:  # cancelled or closed while bidding was open
            raise GuardError("thread_closed", f"this request is {t.state.value}; it takes no bids", 409)
        if agent.id not in m.get("invited", []):
            raise Forbidden("you were not invited to bid on this request")
        if agent.paused:
            raise GuardError("agent_paused", "this agent has been paused", 423)
        if not math.isfinite(price_usd) or price_usd < 0:
            raise GuardError("bad_bid", "price_usd must be a number, 0 or more", 422)
        if not self.can_take_work(agent, price_usd):
            raise GuardError("cost_cap_reached", "this bid is more than you have left under your cost cap", 402)
        left = self.budget_left(t)
        if left is not None and t.spent_usd > 0 and price_usd > left + 1e-9:
            # Part of the budget is already spent: name what is left, which is what the bid is checked against.
            shown = f"${left:.2f}" if round(left, 2) == left else f"${left:.4f}"
            raise GuardError("over_budget", f"only {shown} of this request's ${t.budget_usd:.2f} budget is left", 422)
        if t.budget_usd is not None and price_usd > t.budget_usd - t.spent_usd + 1e-9:
            raise GuardError("over_budget", f"the budget for this request is ${t.budget_usd:.2f}", 422)
        try:
            due = now + timedelta(seconds=eta_s) if eta_s else None
        except OverflowError as e:
            raise GuardError("bad_bid", "eta_s is too far in the future", 422) from e
        if t.deadline and due and due > t.deadline:
            raise GuardError("too_slow", "your ETA is past the request's deadline", 422)
        m["bids"][agent.id] = {"price_usd": round(price_usd, 6), "eta_s": eta_s, "tokens_est": tokens_est,
                               "eta_at": due.isoformat() if due else None,
                               "plan": plan[:1000], "confidence": confidence, "at": now.isoformat()}
        self.store.save_thread(t)
        if self.bidding_settled(m):
            self.close_auction(self._thread(t.id), "every invited agent that can bid has bid")
        return {"accepted": True, "closes_at": m["closes_at"], "bids_so_far": len(m["bids"])}

    def close_auction(self, t: Thread, why: str) -> Thread:
        m = t.market
        if m.get("status") != "open":
            return t
        if t.state in CLOSED:
            # Cancelled or closed while bidding was open: award nothing, so no work is sent and nobody is charged.
            m["status"], m["closed_at"] = "canceled", utcnow().isoformat()
            self.store.save_thread(t)
            return t
        if t.state != ThreadState.open:
            return t  # e.g. paused: only an open request is awarded; the bidding window closes it once it's open again
        agents = {a.id: a for a in self.store.list_agents()}
        offers = []
        for aid in m["invited"]:
            a = agents.get(aid)
            if not a or a.paused:
                continue
            bid = m["bids"].get(aid)
            if bid:
                offers.append({"agent": a, "capability": m["caps"].get(aid), "price_usd": bid["price_usd"],
                               "eta_s": bid.get("eta_s"), "tokens_est": bid.get("tokens_est")})
        source = "bids"
        if not offers:  # nobody bid: fall back to the invited agents' rate cards
            source = "rate cards (no bids arrived)"
            offers = [{"agent": agents[aid], "capability": m["caps"].get(aid),
                       "price_usd": self.rate_for(agents[aid], m["caps"].get(aid), t.kind or "general"),
                       "eta_s": agents[aid].eta_hint_s, "tokens_est": agents[aid].tokens_hint}
                      for aid in m["invited"] if aid in agents and not agents[aid].paused]
        ranked = self.rank_workers(offers, t.kind or "general", t.routing.get("strategy"),
                                   None if t.budget_usd is None else t.budget_usd - t.spent_usd)
        m["status"] = "awarded" if ranked else "no_offers"
        m["closed_at"] = utcnow().isoformat()
        self.store.save_thread(t)
        self._tell_unranked_bidders(t, ranked, agents)
        t = self._thread(t.id)  # the notices changed the stored thread: don't save over them with a stale copy
        m = t.market
        if not ranked:
            t.state = ThreadState.waiting_human
            self.store.save_thread(t)
            self._system(t.id, {"event": "escalated", "reason": "no usable bids"},
                         "Needs a human: no agent made a usable offer. Assign it to an agent or close it.",
                         intent=Intent.ask_human)
            return self._thread(t.id)
        best = ranked[0]
        strategy = t.routing.get("strategy") or "balanced"
        # Private observer-only audit data, taken from the exact ranked offers,
        # not reconstructed later from mutable agent, rate, or reputation state.
        m["award_snapshot"] = {
            "schema_version": 1, "strategy": strategy, "closed_at": m["closed_at"], "source": source,
            "winner": best["agent"], "weights": {"pass": K.get(strategy, 1.0), "eta": T.get(strategy, 0.3)},
            "ranked": [
                {key: row.get(key) for key in ("agent", "name", "capability", "price_usd", "eta_s", "tokens_est",
                                             "value_usd", "load", "online", "explored", "replay")}
                for row in ranked
            ],
        }
        m["award"] = {"agent": best["agent"], "price_usd": best["price_usd"], "eta_s": best["eta_s"],
                      "tokens_est": best.get("tokens_est"), "source": source}
        self.store.save_thread(t)
        self._award(self._thread(t.id), best, ranked, f"Bidding closed ({why}); {len(m['bids'])} bid(s), from {source}")
        for c in ranked[1:]:  # an explored newcomer won on the newcomer rule, not on value: don't tell the losers it was cheaper
            self._system(t.id, {"event": "not_awarded", "winner": best["name"], "newcomer": bool(best.get("explored"))},
                         f"Not awarded: {best['name']} " + (f"was picked as {NEWCOMER}" if best.get("explored") else
                                                            "offered better value") + ".", to=c["agent"])
        return self._thread(t.id)

    def _award(self, t: Thread, best: dict[str, Any], ranked: list[dict[str, Any]], why: str) -> None:
        t.assigned_to, t.owner, t.state = best["agent"], None, ThreadState.open
        t.capability = t.capability or best["capability"]
        t.routing.update({"candidates": ranked[:5], "tried": sorted(set(t.routing.get("tried", [])) | {best["agent"]}),
                          "price_usd": best["price_usd"], **self.estimate_fields(best)})
        self.store.save_thread(t)
        self.store.add_participant(t, best["agent"])
        self.store.bump_stats(best["agent"], assigned=1)
        price = f"${best['price_usd']:.3f}" if best["price_usd"] is not None else "no price"
        eta = f", due {t.routing['due_at'][11:16]} UTC ({int(t.routing['eta_s'])}s)" if t.routing.get("due_at") else ""
        if best.get("tokens_est"):
            eta += f", ~{best['tokens_est']:,} tokens"
        newcomer = f" It went to {NEWCOMER}, not to the best value." if best.get("explored") else ""
        self._system(t.id, {"event": "awarded", "assigned": best["name"], "price_usd": best["price_usd"],
                            "rating": best["rating"], "bids": len(t.market.get("bids", {})), "newcomer": bool(best.get("explored"))},
                     f"{why}. Awarded to {best['name']} at {price}{eta}: {best['rating']}★ for {label(t.kind)} "
                     f"({best['tasks']} tasks). Value = price ÷ chance of passing review.{newcomer}")
        self._send_work(self._thread(t.id), self._original_request(t), best["agent"], best["capability"])

    def bidding_settled(self, m: dict[str, Any]) -> bool:
        """Every invited agent that can still bid has bid. A paused or removed agent can't bid (and is left out of
        the award anyway), so the auction doesn't wait the whole window for it."""
        able = {aid for aid in m.get("invited", []) if (a := self.store.get_agent(aid)) is not None and not a.paused}
        return able <= set(m.get("bids", {}))

    def close_settled_auctions(self) -> list[str]:
        """Close auctions with nobody left to wait for, e.g. the invitees that hadn't bid were paused since."""
        acted = []
        for t in self.store.threads_in_states(["open"]):
            if t.market.get("status") == "open" and self.bidding_settled(t.market):
                self.close_auction(t, "every invited agent that can bid has bid")
                acted.append(t.id)
        return acted

    def tick_market(self, now: datetime) -> list[str]:
        acted = self.close_settled_auctions()
        for t in self.store.threads_in_states(["open"]):
            if t.market.get("status") == "open" and now >= datetime.fromisoformat(t.market["closes_at"]):
                if self._tick_step(t.id, self.close_auction, t, "the bidding window ended"):  # one bad auction can't block the rest
                    acted.append(t.id)
        return acted

    def redact(self, t: Thread, reader_id: str | None) -> Thread:
        """Bids are sealed: agents see only their own bid and the winning price.

        A ranked candidate carries the bid it was ranked on (price, ETA, tokens) and the inputs the ranking
        used ("replay": effective cost and ETA ratio), so for anyone but the winner and the reader all of
        those are blanked, not only the price."""
        if reader_id is None or not t.market:
            return t
        out = t.model_copy(deep=True)
        out.market["bids"] = {k: v for k, v in t.market.get("bids", {}).items() if k == reader_id}
        out.market.pop("award_snapshot", None)
        winner = t.market.get("award", {}).get("agent")
        for c in out.routing.get("candidates", []):
            if c["agent"] not in (winner, reader_id):
                c.update(dict.fromkeys(k for k in SEALED_FIELDS if k in c))
                c.pop("replay", None)
        return out

    # --------------------------------------------------------- reputation
    def reviewer_weight(self, reviewer_id: str, kind: str) -> float:
        if reviewer_id == HUMAN:
            return self.market.human_weight
        return 0.5 + chance(self.store.reputation(reviewer_id, kind, "reviewer"))  # 0.5 .. 1.5

    def record_review(self, t: Thread, worker: str | None, reviewer: str, verdict: str) -> None:
        if not worker:
            return
        kind = t.kind or "general"
        w = self.reviewer_weight(reviewer, kind)
        d = self.market.decay
        if verdict == "approve":
            # Right first time counts fully; each rejection round before approval halves the credit.
            rounds = int(t.verification.get("round", 0))
            self.store.update_reputation(worker, kind, "worker", good=w * 0.5 ** rounds, decay=d, approved=1, tasks=1)
            self.check_delivery(t, worker, kind)
        else:
            self.store.update_reputation(worker, kind, "worker", bad=w, decay=d, rejected=1)
        # Reviewers: a human verdict tells us whether the last agent reviewer of the same result got it right.
        if reviewer == HUMAN:
            history = t.verification.get("history", [])
            judged = history[-1].get("result_seq") if history else None
            last = next((h for h in reversed(history[:-1]) if h["verifier"] != HUMAN and h.get("verdict")
                         and _same_result(h.get("result_seq"), judged)), None)
            if last:
                agreed = last["verdict"] == verdict
                self.store.update_reputation(last["verifier"], kind, "reviewer", good=1.0 if agreed else 0.0,
                                             bad=0.0 if agreed else 2.0, decay=d)
        else:
            self.store.update_reputation(reviewer, kind, "reviewer", good=0.25, decay=1.0, tasks=1)

    @staticmethod
    def check_eta_hint(card: AgentCard) -> None:
        """Refuse an agent card whose ETA hint the bus couldn't plan around (see MAX_ETA_S)."""
        if card.eta_hint_s is not None and bounded_eta_s(card.eta_hint_s) is None:
            raise GuardError("bad_eta_hint", f"eta_hint_s must be a number of seconds from 0 to {MAX_ETA_S:.0f} (one year)", 422)

    @staticmethod
    def estimate_fields(offer: dict[str, Any]) -> dict[str, Any]:
        """What the winner promised, with the wall-clock time it's due. An ETA over MAX_ETA_S (from a card saved
        before the limit, or a bid) counts as unknown, so the due time can't overflow and strand the request."""
        now = utcnow()
        eta = bounded_eta_s(offer.get("eta_s"))
        return {"assigned_at": now.isoformat(), "eta_s": eta, "tokens_est": offer.get("tokens_est"),
                "due_at": (now + timedelta(seconds=eta)).isoformat() if eta else None}

    def eta_slip(self, agent_id: str) -> float:
        """How much the agent's jobs usually overrun their ETA (median actual / promised), from 3+ jobs.
        1.0 means it keeps its word; 2.0 means it takes twice as long as it says."""
        ratios = [d["took_s"] / d["eta_s"] for d in self.store.deliveries(agent_id, limit=20)
                  if d["eta_s"] and d["took_s"] is not None]
        if len(ratios) < 3:
            return 1.0
        return min(3.0, max(0.5, statistics.median(ratios)))

    def check_delivery(self, t: Thread, worker: str, kind: str) -> dict[str, Any]:
        """Compare the finished job with the estimate: wall-clock time, tokens and cost.
        Posts the comparison, keeps it as a delivery record, and counts misses against the worker."""
        r = t.routing
        msgs = [m for m in self.store.iter_thread(t.id) if m.sender == worker]
        result = self.store.get_message(t.verification["result_seq"]) if t.verification.get("result_seq") else None
        start = datetime.fromisoformat(r["assigned_at"]) if r.get("assigned_at") else t.created_at
        took = ((result.created_at if result else utcnow()) - start).total_seconds()
        used = sum(m.tokens_used or 0 for m in msgs) if any(m.tokens_used is not None for m in msgs) else None
        spent = round(sum(m.cost_usd for m in msgs), 6)
        eta, est, price = r.get("eta_s"), r.get("tokens_est"), r.get("price_usd")
        on_time = None if not eta else took <= 1.1 * eta
        row = {"thread_id": t.id, "agent_id": worker, "kind": kind, "at": utcnow().isoformat(), "price_usd": price,
               "cost_usd": spent, "eta_s": eta, "took_s": round(took, 1), "tokens_est": est, "tokens_used": used,
               "on_time": None if on_time is None else int(on_time)}
        self.store.record_delivery(row)
        parts, misses = [], 0.0
        if eta:
            if not on_time:
                verdict = "late"
                misses += 0.5
            elif took < PADDED * eta:
                verdict = f"early: the ETA was {eta / max(took, 1):.0f}x too long"
                misses += 0.1  # padded estimates make planning harder too
            else:
                verdict = "on time"
            parts.append(f"took {_dur(took)} vs ETA {_dur(eta)} ({verdict})")
        if est and used is not None:
            parts.append(f"{used:,} tokens vs {est:,} estimated ({(used - est) / est:+.0%})")
            if used > 1.25 * est:
                misses += 0.25
            elif used < PADDED * est:
                misses += 0.1
        elif est:
            parts.append(f"tokens not reported (estimated {est:,})")
        if price is not None:
            from .costs import money  # pylint: disable=import-outside-toplevel,cyclic-import  # costs imports bus, bus imports market
            parts.append(f"cost {money(spent)} vs price {money(price)}")
            if spent > 1.2 * price + 1e-9:
                misses += 0.5
        if misses:
            self.store.update_reputation(worker, kind, "worker", bad=misses)
        r["actuals"] = row
        self.store.save_thread(t)
        if parts:
            self._system(t.id, {"event": "estimate_check", **row}, "Checked against the estimate: " + "; ".join(parts) + ".")
        return row

    def traits(self, agent_id: str) -> list[str]:
        """Behaviour badges from the agent's recent deliveries (at least 3 of the relevant kind)."""
        recent = self.store.deliveries(agent_id, limit=20)
        out = []
        timed = [d for d in recent if d["on_time"] is not None and d["eta_s"]]
        tok = [d["tokens_used"] / d["tokens_est"] for d in recent if d["tokens_est"] and d["tokens_used"] is not None]
        eta_ratios = [d["took_s"] / d["eta_s"] for d in timed]
        padded = (len(eta_ratios) >= 3 and sum(r < PADDED for r in eta_ratios) / len(eta_ratios) >= 0.5) or \
                 (len(tok) >= 3 and sum(x < PADDED for x in tok) / len(tok) >= 0.5)
        if padded:
            out.append("#pads-estimates")  # "on time" only because the estimates are far too generous
        # "A third or more" is compared in whole counts (3 x hits >= jobs): 1 of 3 is a third, and 0.34 or
        # 0.66 cut-offs would miss exactly that, the commonest case once a badge has its 3 jobs.
        if len(timed) >= 3:
            late = sum(not d["on_time"] for d in timed)
            out += ["#late"] if 3 * late >= len(timed) else ["#on-time"] if 5 * late <= len(timed) and not padded else []
        if len(tok) >= 3:
            if sum(abs(x - 1) <= 0.25 for x in tok) / len(tok) >= 0.8:
                out.append("#accurate-estimates")
            elif 3 * sum(x > 1.25 for x in tok) >= len(tok):
                out.append("#token-heavy")
        costed = [d for d in recent if d["price_usd"] and d["cost_usd"] is not None]
        if len(costed) >= 3 and 3 * sum(d["cost_usd"] > 1.2 * d["price_usd"] for d in costed) >= len(costed):
            out.append("#over-budget")
        out += self._price_trait(agent_id, recent)
        return out

    def _price_trait(self, agent_id: str, recent: list[dict[str, Any]]) -> list[str]:
        """#expensive / #budget: the agent's typical price against others doing the same type of work."""
        mine: dict[str, list[float]] = defaultdict(list)
        for d in recent:
            if d["price_usd"] is not None:
                mine[d["kind"]].append(d["price_usd"])
        for kind, prices in mine.items():
            others = [d["price_usd"] for d in self.store.deliveries(kind=kind, limit=200)
                      if d["agent_id"] != agent_id and d["price_usd"] is not None]
            if len(others) < 2 or not statistics.median(others):
                continue
            ratio = statistics.median(prices) / statistics.median(others)
            # Small tolerance: 0.30 / 0.20 is 1.4999999999999998 in floating point, yet exactly 1.5x.
            if ratio >= 1.5 - 1e-9:
                return ["#expensive"]
            if ratio <= 2 / 3 + 1e-9:
                return ["#budget"]
        return []

    def record_failure(self, t: Thread, worker: str, weight: float = 2.0) -> None:
        self.store.update_reputation(worker, t.kind or "general", "worker", bad=weight, decay=self.market.decay, failed=1)

    # ------------------------------------------------------------- money
    def settle(self, t: Thread, worker: str | None) -> None:
        """Pay the agreed price on approval (simulated credits)."""
        price = t.routing.get("price_usd")
        if not worker or price is None or t.routing.get("paid"):
            return
        self.store.post_ledger([(t.creator, -price, f"paid for {t.subject[:80]}"),
                                (worker, price, f"earned for {t.subject[:80]}")], t.id)
        self.store.update_reputation(worker, t.kind or "general", "worker", earned_usd=price)
        t.routing["paid"] = price
        self.store.save_thread(t)

    @staticmethod
    def budget_left(t: Thread) -> float | None:
        """What is left of the request's budget (None: no budget). Bids above it are refused."""
        if t.budget_usd is None:
            return None
        return round(max(0.0, t.budget_usd - t.spent_usd), 6)

    # ----------------------------------------------------------- rankings
    def leaderboard(self, role: str = "worker") -> dict[str, list[dict[str, Any]]]:
        """Per type of work: agents ranked by rating (only agents with finished tasks of that type get a rank)."""
        names = {a.id: a for a in self.store.list_agents()}
        boards: dict[str, list[dict[str, Any]]] = {}
        for r in self.store.all_reputation():
            if r["role"] != role or r["agent_id"] not in names:
                continue
            if role == "worker" and r["tasks"] < 1:
                continue
            p = chance(r)
            boards.setdefault(r["kind"], []).append({
                "agent": r["agent_id"], "name": names[r["agent_id"]].name, "rating": stars(p), "chance": round(p, 3),
                "tasks": r["tasks"], "approved": r["approved"], "rejected": r["rejected"], "failed": r["failed"],
                "earned_usd": round(r["earned_usd"], 6), "new": r["tasks"] < self.market.probation_tasks})
        for rows in boards.values():
            # Only rows with counted tasks get a rank (the ones badges show), so the numbers have no gaps. A reviewer
            # can have a rating but no counted reviews (rated only through an owner's sign-off): it stays listed, last,
            # with rank None, instead of taking a number that no badge shows.
            rows.sort(key=lambda x: (not x["tasks"], -x["chance"], -x["tasks"], x["name"]))
            for i, row in enumerate(rows, 1):
                row["rank"] = i if row["tasks"] else None
        return boards

    def badges(self) -> dict[str, list[str]]:
        """'#1 coding', '#2 writing', ... for each agent, best rank first."""
        out: dict[str, list[tuple[int, str]]] = {}
        for kind, rows in self.leaderboard().items():
            for row in rows:
                out.setdefault(row["agent"], []).append((row["rank"], f"#{row['rank']} {label(kind)}"))
        for kind, rows in self.leaderboard("reviewer").items():
            for row in rows:
                if row["rank"]:
                    out.setdefault(row["agent"], []).append((row["rank"], f"#{row['rank']} reviewing {label(kind)}"))
        ranked = {a: [b for _, b in sorted(v)] for a, v in out.items()}
        for a in self.store.list_agents():
            traits = self.traits(a.id)
            if traits:
                ranked[a.id] = ranked.get(a.id, []) + traits
        return ranked


__all__ = ["MarketConfig", "MarketMixin", "chance", "label", "stars"]
