"""Thread evals: score finished work on outcome, cost and turns, and compare two sets of threads.

The owner of several agents wants three plain answers about recorded work: did it get done,
what did it cost, and how much back-and-forth did it take. This module reads recorded threads
(never sends anything), turns each one into a small snapshot, and scores those snapshots overall,
per agent and per type of work. `compare_threads` puts two sets side by side, for example the
threads before and after a routing change, adjusts for a change in the mix of work, and says
whether the change made things better, worse or neither, with the thresholds it used.

A routing change can then be checked on recorded threads before it ships:

    amsg thread-evals --db before.db --dump > before.json
    amsg thread-evals --db after.db --baseline before.json --fail-on-regression

Unfinished threads are counted but never scored: their cost and turns are not final.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
import tempfile
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from fastapi import Depends, FastAPI, HTTPException, Query

from .bus import Bus
from .models import Intent, Thread
from .store import Store

SUCCESS = ("approved", "done")          # approved: a reviewer (or the owner) approved it; done: closed without a review
FINISHED = (*SUCCESS, "failed")
OUTCOMES = (*FINISHED, "open")          # open: still in progress, paused or waiting on someone
MAX_THREADS = 2000                      # most recent threads one report reads
MAX_MESSAGES = 10_000                   # per thread; longer threads are scored on their first 10,000 envelopes
LIMITATIONS = [
    "Scores what happened; it does not replay work or say what another agent would have done (see route-replay).",
    "Unfinished threads are counted but left out of rates, cost and turns, because those are not final yet.",
    "Plan threads that split a big ask are skipped; each of their steps is scored as its own thread.",
    "Two sets of threads differ in more than routing. The mix-adjusted figures only correct for the type of work.",
]


@dataclass(frozen=True)
class Rules:
    """When a comparison counts as a regression. Defaults favour 'not enough data' over a false alarm."""

    min_finished: int = 20            # finished threads needed on each side before any verdict
    min_coverage: float = 0.5         # share of the baseline's finished work whose type also appears in the candidate
    max_success_drop: float = 0.05    # absolute drop in success rate (0.05 = 5 points)
    max_cost_rise: float = 0.20       # relative rise in mean cost per finished thread
    max_turns_rise: float = 0.20      # relative rise in mean agent turns per finished thread

    def __post_init__(self) -> None:
        # NaN compares false with everything, so `nan < 0` would let it through and quietly switch a check off.
        for name, value in asdict(self).items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if self.min_finished < 1 or not 0 <= self.min_coverage <= 1:
            raise ValueError("min_finished must be at least 1 and min_coverage between 0 and 1")
        if min(self.max_success_drop, self.max_cost_rise, self.max_turns_rise) < 0:
            raise ValueError("thresholds can't be negative")


def outcome_of(state: str, verification_status: str | None) -> str:
    if state == "done":
        return "approved" if verification_status in ("approved", "overridden") else "done"
    return "failed" if state == "failed" else "open"


def _when(value: Any) -> datetime:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        # Python 3.10's fromisoformat does not accept the UTC suffix emitted by Pydantic.
        moment = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    else:
        raise ValueError("created_at must be an ISO 8601 time")
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def snapshot(t: Thread, messages: Iterable[Any], names: dict[str, str]) -> dict[str, Any]:
    """One thread as the numbers the evals use. `messages` are the thread's stored envelopes, oldest first.

    turns: agent envelopes after the opening ask. human_turns: the owner's envelopes after it, plus ask_human requests.
    """
    agent_turns = human_turns = asks = 0
    for n, env in enumerate(messages):
        asks += env.intent == Intent.ask_human
        if n:  # the opening ask starts the work; it is not a turn
            agent_turns += env.sender_kind == "agent"
            human_turns += env.sender_kind == "human"
    worker = t.owner or t.assigned_to
    return {"id": t.id, "kind": t.kind or "general", "agent": names.get(worker, worker) if worker else None,
            "outcome": outcome_of(t.state.value, t.verification.get("status")), "cost_usd": round(t.spent_usd, 6),
            "turns": agent_turns, "human_turns": human_turns + asks,
            "reassignments": max(0, len(t.routing.get("tried") or []) - 1),
            "review_rounds": len(t.verification.get("history") or []),
            "plan": bool(t.blackboard.get("plan")), "created_at": t.created_at.isoformat()}


def store_snapshots(store: Store, limit: int = 200) -> list[dict[str, Any]]:
    """Snapshots of the most recently updated threads, newest first. Reads only."""
    if not 1 <= limit <= MAX_THREADS:
        raise ValueError(f"limit must be between 1 and {MAX_THREADS}")
    names = {a.id: a.name for a in store.list_agents()}
    return [snapshot(t, store.thread_messages(t.id, 0, MAX_MESSAGES), names) for t in store.list_threads(limit)]


def db_snapshots(path: str, limit: int = 200) -> list[dict[str, Any]]:
    """Snapshots from a database file, which is opened read-only and copied, so a live server is not touched."""
    source = Path(path).resolve()
    if not source.is_file():
        raise ValueError(f"no database at {path}")
    with tempfile.TemporaryDirectory(prefix="amsg-evals-") as tmp:
        copy = str(Path(tmp) / "snapshot.db")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
        store = Store(copy)
        rows = store_snapshots(store, limit)
        del store  # drops the copy's only connection before its folder is removed
    return rows


def check_rows(rows: Any) -> list[dict[str, Any]]:
    """Validate snapshots read from a file; fail closed on anything that would skew a score."""
    if not isinstance(rows, list):
        raise ValueError("input must be an array of thread snapshots")
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in seen:
            raise ValueError("every thread needs a unique string id")
        seen.add(row["id"])
        if row.get("outcome") not in OUTCOMES:
            raise ValueError(f"thread {row['id']!r}: outcome must be one of {', '.join(OUTCOMES)}")
        cost = row.get("cost_usd")
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost < float("inf"):
            raise ValueError(f"thread {row['id']!r}: cost_usd must be a number of 0 or more")
        for key in ("turns", "human_turns", "reassignments", "review_rounds"):
            value = row.get(key, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"thread {row['id']!r}: {key} must be a whole number of 0 or more")
        if not isinstance(row.get("kind", "general"), str) or not isinstance(row.get("agent"), (str, type(None))):
            raise ValueError(f"thread {row['id']!r}: kind and agent must be text")
        if "created_at" in row:
            _when(row["created_at"])
    return rows


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 6) if whole else None


def _mean(values: list[float]) -> float | None:
    return round(statistics.mean(values), 6) if values else None


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 6) if values else None


def stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    finished = [r for r in rows if r["outcome"] in FINISHED]
    good = sum(r["outcome"] in SUCCESS for r in finished)
    cost = [r["cost_usd"] for r in finished]
    turns = [r.get("turns", 0) for r in finished]
    return {"threads": len(rows), "finished": len(finished), "open": len(rows) - len(finished),
            "success_rate": _ratio(good, len(finished)),
            "checked_rate": _ratio(sum(r["outcome"] == "approved" for r in finished), len(finished)),
            "failed_rate": _ratio(sum(r["outcome"] == "failed" for r in finished), len(finished)),
            "mean_cost_usd": _mean(cost), "median_cost_usd": _median(cost),
            "cost_per_success_usd": round(sum(cost) / good, 6) if good else None,
            "mean_turns": _mean(turns), "median_turns": _median(turns),
            "human_touch_rate": _ratio(sum(r.get("human_turns", 0) > 0 for r in finished), len(finished)),
            "mean_reassignments": _mean([r.get("reassignments", 0) for r in finished]),
            "mean_review_rounds": _mean([r.get("review_rounds", 0) for r in finished])}


def _group(rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], str]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return {name: stats(groups[name]) for name in sorted(groups)}


def _scored(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if not r.get("plan")]


def score_threads(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Outcome, cost and turns: overall, per agent and per type of work."""
    rows = check_rows(rows)
    scored = _scored(rows)
    return {"overall": stats(scored),
            "by_agent": _group(scored, lambda r: r.get("agent") or "(unassigned)"),
            "by_kind": _group(scored, lambda r: r.get("kind") or "general"),
            "plans_skipped": len(rows) - len(scored), "limitations": LIMITATIONS}


def split_at(rows: list[dict[str, Any]], moment: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Threads started before `moment`, and threads started at or after it."""
    cut = _when(moment)
    rows = check_rows(rows)
    if any("created_at" not in r for r in rows):
        raise ValueError("every thread needs created_at to split by time")
    return [r for r in rows if _when(r["created_at"]) < cut], [r for r in rows if _when(r["created_at"]) >= cut]


def _adjusted(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], float | None]:
    """Weight both sides by the baseline's mix of finished work, on the types of work both sides finished."""
    total = sum(s["finished"] for s in before.values())
    shared = [k for k, s in before.items() if s["finished"] and after.get(k, {}).get("finished")]
    weight = sum(before[k]["finished"] for k in shared)
    out: dict[str, Any] = {}
    for metric in ("success_rate", "mean_cost_usd", "mean_turns"):
        for side, groups in (("before", before), ("after", after)):
            out.setdefault(side, {})[metric] = round(sum(groups[k][metric] * before[k]["finished"] for k in shared) / weight, 6) \
                if weight else None
    return out, _ratio(weight, total)


def _rise(old: float | None, new: float | None) -> float | None:
    if old is None or new is None or old <= 0:
        return None  # no baseline to compare against; never read a rise from zero as a regression
    return round((new - old) / old, 6)


def compare_threads(before: list[dict[str, Any]], after: list[dict[str, Any]], rules: Rules | None = None) -> dict[str, Any]:
    """Is `after` better, worse or about the same as `before`? Says why, with the thresholds used."""
    rules = rules or Rules()
    base, cand = _scored(check_rows(before)), _scored(check_rows(after))
    by_kind_before = _group(base, lambda r: r.get("kind") or "general")
    by_kind_after = _group(cand, lambda r: r.get("kind") or "general")
    adjusted, coverage = _adjusted(by_kind_before, by_kind_after)
    old, new = adjusted["before"], adjusted["after"]
    changes = {"success_rate": None if old["success_rate"] is None or new["success_rate"] is None
               else round(new["success_rate"] - old["success_rate"], 6),
               "mean_cost_usd": _rise(old["mean_cost_usd"], new["mean_cost_usd"]),
               "mean_turns": _rise(old["mean_turns"], new["mean_turns"])}
    regressions, improvements = [], []
    for metric, limit, higher_is_better in (("success_rate", rules.max_success_drop, True),
                                            ("mean_cost_usd", rules.max_cost_rise, False),
                                            ("mean_turns", rules.max_turns_rise, False)):
        change = changes[metric]
        if change is None:
            continue
        signed = change if higher_is_better else -change
        if signed < -limit:
            regressions.append(metric)
        elif signed > limit:
            improvements.append(metric)
    left, right = stats(base), stats(cand)
    if min(left["finished"], right["finished"]) < rules.min_finished:
        verdict, why = "not_enough_data", f"each side needs {rules.min_finished} finished threads"
    elif coverage is None or coverage < rules.min_coverage:
        verdict, why = "not_comparable", "the two sets have too little type of work in common"
    elif regressions:
        verdict, why = "worse", "past the threshold: " + ", ".join(regressions)
    elif improvements:
        verdict, why = "better", "past the threshold: " + ", ".join(improvements)
    else:
        verdict, why = "same", "no change past the thresholds"
    return {"verdict": verdict, "why": why, "regressions": regressions if verdict == "worse" else [],
            "before": left, "after": right, "mix_adjusted": adjusted, "changes": changes,
            "coverage": coverage, "rules": asdict(rules),
            "by_kind": {"before": by_kind_before, "after": by_kind_after}, "limitations": LIMITATIONS}


def _read(path: str) -> list[dict[str, Any]]:
    return check_rows(json.loads(Path(path).read_text(encoding="utf-8")))


def run_cli(a: argparse.Namespace) -> int:
    """Print a report as JSON. Exit 0, 1 for a regression with --fail-on-regression, or 2 for bad input."""
    worse = False
    try:
        rows = db_snapshots(a.db, a.limit) if a.db else _read(a.input)
        if a.dump:
            print(json.dumps(rows, indent=2, allow_nan=False))
            return 0
        report = score_threads(rows)
        if a.baseline or a.split_at:
            given = {"min_finished": a.min_threads, "max_success_drop": a.max_success_drop,
                     "max_cost_rise": a.max_cost_rise, "max_turns_rise": a.max_turns_rise}
            rules = Rules(**{k: v for k, v in given.items() if v is not None})
            before, after = (_read(a.baseline), rows) if a.baseline else split_at(rows, a.split_at)
            report["comparison"] = compare_threads(before, after, rules)
        print(json.dumps(report, indent=2, allow_nan=False))
        worse = report.get("comparison", {}).get("verdict") == "worse"
    except (OSError, ValueError, sqlite3.Error) as ex:
        print(f"thread evals: {ex}", file=sys.stderr)
        return 2
    return 1 if a.fail_on_regression and worse else 0


def mount_thread_evals(app: FastAPI, bus: Bus, observer_auth: Callable[..., None]) -> None:
    @app.get("/v1/observe/thread-evals", dependencies=[Depends(observer_auth)])
    def thread_evals(limit: int = Query(200, ge=1, le=MAX_THREADS), split: str | None = Query(None, alias="split_at")) -> dict[str, Any]:
        """Outcome, cost and turns of recorded threads; with split_at, before and after that time compared."""
        rows = store_snapshots(bus.store, limit)
        report = score_threads(rows)
        if split:
            try:
                report["comparison"] = compare_threads(*split_at(rows, split))
            except ValueError as ex:
                raise HTTPException(422, str(ex)) from ex
        return report
