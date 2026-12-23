"""Offline decision replay; unknown counterfactual outcomes remain unknown."""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from .market import worker_value

BASELINE = "balanced"
POLICIES = (BASELINE, "cheapest", "quality")


def _number(x: Any, low: float, high: float = math.inf) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and low <= x <= high


def _timestamp(value: Any, route_id: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"route {route_id!r} has a timestamp that is not an ISO-8601 string")
    # Python 3.10's fromisoformat does not accept the UTC suffix emitted by Pydantic.
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _pickup(assignment: Any, claim: Any, route_id: str) -> float | None:
    if not claim:
        return None
    start, end = _timestamp(assignment, route_id), _timestamp(claim, route_id)
    # Subtracting an offset-free time from a UTC one raises TypeError; report it as a bad record instead.
    if (start.utcoffset() is None) != (end.utcoffset() is None):
        raise ValueError(f"route {route_id!r} mixes timestamps with and without a UTC offset")
    delta = (end - start).total_seconds()
    return delta if delta >= 0 else None


def _candidates(note: Any, thread_id: str) -> list[dict[str, Any]]:
    """Recorded notes are untrusted JSON: reject shapes that would otherwise raise KeyError or TypeError."""
    payload = note.get("payload") if isinstance(note, dict) else None
    candidates = (payload.get("candidates") if isinstance(payload, dict) else None) or []
    if not isinstance(candidates, list) or any(not isinstance(c, dict) or not isinstance(c.get("agent"), str) for c in candidates):
        raise ValueError(f"route {thread_id!r} has candidates without a string agent")
    return candidates


def load_routes(path: str, limit: int = 100) -> list[dict[str, Any]]:
    """Read first-assignment ranked offers and only outcomes attributable to that worker."""
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    out = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # Pin a consistent snapshot for the follow-on lookups.
        for route in db.execute("""
            SELECT m.thread_id, m.data AS route, t.data AS current, d.agent_id, d.cost_usd
            FROM messages m JOIN threads t ON t.id = m.thread_id
            LEFT JOIN deliveries d ON d.thread_id = m.thread_id
            WHERE m.sender='system' AND json_extract(m.data, '$.payload.event')='routed'
            ORDER BY m.seq DESC LIMIT ?
        """, (limit,)):
            note, thread = json.loads(route["route"]), json.loads(route["current"])
            candidates = _candidates(note, route["thread_id"])
            if not candidates:
                continue
            initial = candidates[0]["agent"]
            if not isinstance(thread, dict) or any(not isinstance(thread.get(k) or {}, dict) for k in ("routing", "verification")):
                raise ValueError(f"route {route['thread_id']!r} has a malformed thread record")
            routing = thread.get("routing") or {}
            outcomes: dict[str, Any] = {}
            if routing.get("tried") == [initial] and thread.get("owner") == initial:
                verification = (thread.get("verification") or {}).get("status")
                state = thread.get("state")
                # Only a recorded approval is scored positively. Work closed with review
                # disabled or overridden does not supply a ground-truth approval.
                approval = True if verification == "approved" else False if state == "failed" else None
                claim = db.execute("""SELECT json_extract(data,'$.created_at') FROM messages
                                      WHERE thread_id=? AND sender='system'
                                        AND json_extract(data,'$.payload.event')='claimed'
                                        AND json_extract(data,'$.payload.owner')=?
                                      ORDER BY seq LIMIT 1""", (route["thread_id"], initial)).fetchone()
                outcomes[initial] = {"approved": approval,
                                     "cost_usd": route["cost_usd"] if route["agent_id"] == initial else None,
                                     "pickup_s": _pickup(note.get("created_at"), claim[0] if claim else None, route["thread_id"])}
            out.append({"id": route["thread_id"], "offers": candidates, "outcomes": outcomes,
                        "exact": bool(routing.get("requested_capability")), "snapshot_scope": "recorded_shortlist"})
    return out


def _choose(row: dict[str, Any], strategy: str) -> tuple[str, bool]:
    offers = row["offers"]
    known = [o["price_usd"] for o in offers if _number(o.get("price_usd"), 0)]
    eta = [o["credible_eta_s"] for o in offers if _number(o.get("credible_eta_s"), 1e-12)]
    fallback = statistics.median(known) if known else 1.0
    typical = statistics.median(eta) if eta else None
    ranked = []
    for offer in offers:
        memo = offer.get("replay") or {}
        if not isinstance(memo, dict):
            raise ValueError(f"invalid replay metadata in route {row['id']!r}")
        cost = memo.get("effective_cost", offer.get("price_usd"))
        cost = fallback if cost is None else cost
        chance = memo.get("pass_chance", offer.get("chance"))
        eta_c = offer.get("credible_eta_s")
        ratio = memo.get("eta_ratio", (eta_c / typical if _number(eta_c, 1e-12) else 1.25) if typical else 1.0)
        load, online, exact = offer.get("load", 0), offer.get("online", False), memo.get("exact", row.get("exact", False))
        # Recorded snapshots are untrusted JSON: a string such as "false" is truthy and would flip the ranking.
        if not isinstance(online, bool) or not isinstance(exact, bool):
            raise ValueError(f"invalid online/exact flags in route {row['id']!r}; expected true or false")
        if not _number(cost, 0) or not _number(chance, 1e-12, 1) or not _number(ratio, 1e-12) or not _number(load, 0):
            raise ValueError(f"invalid ranking features in route {row['id']!r}")
        score = worker_value(cost=cost, pass_chance=chance, load=load, online=online, exact=exact,
                             eta_ratio=ratio, strategy=strategy)
        # Recorded offers are untrusted: a non-string name would make the tie-break comparison raise TypeError.
        name = offer.get("name") or offer["agent"]
        if not isinstance(name, str):
            raise ValueError(f"invalid offer name in route {row['id']!r}")
        ranked.append((round(score, 6), -round(chance, 3), name, offer["agent"]))
    return min(ranked)[-1], any(not o.get("replay") for o in offers)


def _metrics(samples: list[dict[str, Any]]) -> dict[str, Any]:
    approvals = [s["approved"] for s in samples if isinstance(s.get("approved"), bool)]
    cost = [s["cost_usd"] for s in samples if _number(s.get("cost_usd"), 0)]
    pickup = [s["pickup_s"] for s in samples if _number(s.get("pickup_s"), 0)]
    return {"approval_samples": len(approvals), "approved_result_rate": sum(approvals) / len(approvals) if approvals else None,
            "cost_samples": len(cost), "mean_cost_usd": statistics.mean(cost) if cost else None,
            "pickup_samples": len(pickup), "mean_pickup_seconds": statistics.mean(pickup) if pickup else None}


def _common_outcomes(observed: dict[str, Any], cohort: Any) -> dict[str, Any]:
    return {
        k: observed.get(k) if all(test(o.get(k)) for o in cohort) else None
        for k, test in (("approved", lambda x: isinstance(x, bool)),
                        ("cost_usd", lambda x: _number(x, 0)), ("pickup_s", lambda x: _number(x, 0)))
    }


def replay_routes(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Rank saved features; report common-support outcomes separately from arm-specific observations."""
    if not isinstance(rows, list):
        raise ValueError("input must be an array of route snapshots")
    all_samples: dict[str, list[dict[str, Any]]] = {k: [] for k in POLICIES}
    paired_samples: dict[str, list[dict[str, Any]]] = {k: [] for k in POLICIES}
    baseline_pairs: dict[str, dict[str, list[dict[str, Any]]]] = {
        k: {BASELINE: [], k: []} for k in POLICIES if k != BASELINE
    }
    decisions, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in seen:
            raise ValueError("every route needs a unique string id")
        seen.add(row["id"])
        offers, outcomes = row.get("offers"), row.get("outcomes", {})
        if not isinstance(offers, list) or not offers or not isinstance(outcomes, dict) or any(
                not isinstance(o, dict) or not isinstance(o.get("agent"), str) for o in offers):
            raise ValueError(f"route {row['id']!r} needs candidate offers and an optional outcome map")
        if len({o["agent"] for o in offers}) != len(offers):
            raise ValueError(f"duplicate agents in route {row['id']!r}")
        selections, observed, approximate = {}, {}, False
        for strategy in POLICIES:
            pick, approx = _choose(row, strategy)
            approximate |= approx
            selections[strategy] = pick
            obs = outcomes.get(pick, {})
            if not isinstance(obs, dict):
                raise ValueError("an outcome must be an object")
            all_samples[strategy].append(obs)
            observed[strategy] = obs
        # Compare each metric only on the same rows. Approvals, cost and pickup can
        # have different support; never turn missing evidence into a rejection or zero cost.
        for strategy, obs in observed.items():
            paired_samples[strategy].append(_common_outcomes(obs, observed.values()))
        # A baseline comparison should not lose coverage just because a third policy selected an unobserved worker.
        for alternative, samples in baseline_pairs.items():
            cohort = [observed[BASELINE], observed[alternative]]
            for strategy in samples:
                samples[strategy].append(_common_outcomes(observed[strategy], cohort))
        decisions.append({"id": row["id"], "selections": selections, "approximate_features": approximate,
                          "snapshot_scope": row.get("snapshot_scope", "supplied_offers")})
    return {"routes": len(decisions), "different_choices": sum(len(set(d["selections"].values())) > 1 for d in decisions),
            "baseline": BASELINE,
            "baseline_comparisons": {k: {p: _metrics(rows) for p, rows in pairs.items()}
                                     for k, pairs in baseline_pairs.items()},
            "policies": {k: _metrics(all_samples[k]) for k in POLICIES},
            "paired_policies": {k: _metrics(paired_samples[k]) for k in POLICIES}, "decisions": decisions,
            "limitations": ["Offline ranking of saved candidates; no exploration, reassignments or live actions.",
                            "Observational coverage is not causality. Unobserved counterfactual outcomes are excluded.",
                            "Recorded shortlists can omit eligible offers; old rounded features are approximate."]}
