"""Cost shown per task: what each task cost, who spent it, and how it compares with the budget.

Agents report what producing each message cost them (`cost_usd`, `tokens_used` on the envelope);
the bus already adds that up on the thread (`spent_usd`). The marketplace records the agreed
price and what was paid on approval. This module turns those numbers into plain answers:
"$0.024 · 12% of the $0.20 budget", per task, per agent, per type of work, and for the week.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

from fastapi import Depends, FastAPI, Query

from .bus import HUMAN, SYSTEM, Bus
from .caps import cap_zone
from .models import Thread, utcnow
from .store import Store

NEAR_BUDGET = 0.8  # warn at 80% of a task's budget
BUDGET_SLACK_USD = 1e-9  # the same float slack guards.check_send allows before refusing a message as over budget


def money(usd: float | None) -> str:
    """$1.23, $0.02, $0.0042: enough digits to see sub-cent model costs."""
    if usd is None:
        return "-"
    if usd == 0:
        return "$0"
    if abs(usd) >= 1:
        return f"${usd:,.2f}"
    if abs(float(f"{usd:.4f}")) >= 0.01:  # choose after rounding: 0.00999 is shown as $0.01, never as $0.0100
        s = f"{usd:.3f}"
        return "$" + (s[:-1] if s.endswith("0") else s)
    return f"${usd:.4f}"


def agreed_price(t: Thread) -> float | None:
    """The price that is paid on approval: the current worker's, as routing records it.

    A reroute, hand-off or reassignment replaces the worker and its price in `routing`, and that is
    what `settle` pays; the auction's award keeps the first winner's price, so it is only a fallback
    for threads with no routed price at all.
    """
    if "price_usd" in t.routing:
        price = t.routing["price_usd"]
    else:
        price = (t.market.get("award") or {}).get("price_usd")
    return float(price) if price is not None else None


def budget_share(t: Thread) -> float | None:
    if not t.budget_usd:
        return None
    return t.spent_usd / t.budget_usd


def cost_label(t: Thread) -> str:
    """One short line for a task row: what it cost so far, against its budget."""
    if t.spent_usd <= 0:
        price = agreed_price(t)
        return f"Agreed price {money(price)}" if price else ""
    out = money(t.spent_usd)
    share = budget_share(t)
    if share is not None:
        out += f" · {round(share * 100)}% of the {money(t.budget_usd)} budget"
        if t.spent_usd > t.budget_usd + BUDGET_SLACK_USD:
            out += " (over)"
        elif t.spent_usd >= t.budget_usd - BUDGET_SLACK_USD:  # all of it spent; guards refuse more, so not over
            out += " (budget used up)"
        elif share >= NEAR_BUDGET:
            out += " (near the limit)"
    return out


def task_cost(store: Store, t: Thread) -> dict[str, Any]:
    """Everything known about one task's cost."""
    names = {a.id: a.name for a in store.list_agents()}
    names.update({HUMAN: "you", SYSTEM: "messenger"})
    by_agent: dict[str, dict[str, Any]] = {}
    tokens = 0
    for env in store.iter_thread(t.id):
        if not env.cost_usd and not env.tokens_used:
            continue
        row = by_agent.setdefault(env.sender, {"agent": names.get(env.sender, env.sender), "cost_usd": 0.0, "tokens": 0,
                                               "messages": 0})
        row["cost_usd"] = round(row["cost_usd"] + env.cost_usd, 6)
        row["tokens"] += env.tokens_used or 0
        row["messages"] += 1
        tokens += env.tokens_used or 0
    share = budget_share(t)
    return {"thread_id": t.id, "subject": t.subject, "state": t.state.value, "kind": t.kind,
            "spent_usd": round(t.spent_usd, 6), "tokens": tokens, "budget_usd": t.budget_usd,
            "budget_used": round(share, 4) if share is not None else None,
            "agreed_price_usd": agreed_price(t), "paid_usd": t.routing.get("paid"),
            "by_agent": sorted(by_agent.values(), key=lambda r: -r["cost_usd"]), "label": cost_label(t),
            "note": "Costs are what agents report for producing their messages; the agreed price is what the "
                    "marketplace pays (in simulated credits) when the result is approved."}


def _window_spend(store: Store, t: Thread, since: datetime, today: datetime, now: datetime,
                  by_agent: dict[str, float]) -> tuple[float, float, int]:
    """What one thread's own messages cost in the window and today, and their tokens; adds to by_agent.

    Counts each message by when it was sent, not when its thread started, and only the thread's own
    messages: a plan's parent thread carries its steps' total in `spent_usd`, which would count it twice.
    """
    window = day = 0.0
    tokens = 0
    for env in store.thread_messages(t.id, 0, 10_000):
        if not since <= env.created_at <= now:
            continue
        tokens += env.tokens_used or 0
        if not env.cost_usd:
            continue
        window += env.cost_usd
        by_agent[env.sender] = round(by_agent.get(env.sender, 0.0) + env.cost_usd, 6)
        if env.created_at >= today:
            day += env.cost_usd
    return window, day, tokens


def cost_summary(store: Store, days: int = 7, now: datetime | None = None, limit: int = 1000) -> dict[str, Any]:
    """Spending over the last `days` days: totals, by agent, by type of work, the costliest tasks.

    Money counts on the day it was spent (each message's own time), so a task started last week that
    spent today shows in today's and this week's spend. "Today" starts at midnight in the owner's time
    zone, the same day the cost caps count.
    """
    now = now or utcnow()
    since = now - timedelta(days=days)
    today = now.astimezone(cap_zone()).replace(hour=0, minute=0, second=0, microsecond=0)
    names = {a.id: a.name for a in store.list_agents()}
    by_agent: dict[str, float] = {}
    by_kind: dict[str, dict[str, Any]] = {}
    threads: list[Thread] = []
    total = today_usd = 0.0
    tokens = 0
    for t in store.list_threads(limit):
        if t.updated_at < since:
            continue  # nothing sent on it in the window
        spent, spent_today, used = _window_spend(store, t, since, today, now, by_agent)
        if spent <= 0 and not since <= t.created_at <= now:
            continue  # neither opened nor spent on in the window
        threads.append(t)
        total, today_usd, tokens = total + spent, today_usd + spent_today, tokens + used
        k = by_kind.setdefault(t.kind or "general", {"kind": t.kind or "general", "tasks": 0, "cost_usd": 0.0})
        k["tasks"] += 1
        k["cost_usd"] = round(k["cost_usd"] + spent, 6)
    total = round(total, 6)
    finished = [t for t in threads if t.state.value in ("done", "failed")]
    flagged = [t for t in threads if (budget_share(t) or 0) >= NEAR_BUDGET]
    return {
        "days": days, "since": since.isoformat(), "tasks": len(threads), "total_usd": total, "tokens": tokens,
        "today_usd": round(today_usd, 6),
        "average_per_finished_task_usd": round(sum(t.spent_usd for t in finished) / len(finished), 6) if finished else None,
        "by_agent": sorted(({"agent": names.get(a, "you" if a == HUMAN else a), "cost_usd": c} for a, c in by_agent.items()),
                           key=lambda r: -r["cost_usd"]),
        "by_kind": sorted(by_kind.values(), key=lambda r: -r["cost_usd"]),
        "costliest": [{"thread_id": t.id, "subject": t.subject, "cost_usd": t.spent_usd, "label": cost_label(t)}
                      for t in sorted(threads, key=lambda t: -t.spent_usd)[:5] if t.spent_usd > 0],
        "near_or_over_budget": [{"thread_id": t.id, "subject": t.subject, "label": cost_label(t)} for t in flagged],
        "headline": f"{money(total)} on {len(threads)} task{'s' if len(threads) != 1 else ''} in the last {days} "
                    f"day{'s' if days != 1 else ''}",
    }


def mount_costs(app: FastAPI, bus: Bus, observer_auth: Callable[..., None]) -> None:
    auth = [Depends(observer_auth)]

    @app.get("/v1/observe/threads/{thread_id}/cost", dependencies=auth)
    def thread_cost(thread_id: str) -> dict[str, Any]:
        """What one task cost: total, by agent, tokens, budget used, agreed price and payment."""
        return task_cost(bus.store, bus.get_thread(thread_id))

    @app.get("/v1/observe/costs", dependencies=auth)
    def costs(days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
        """Spending over the last few days: by agent, by type of work, and the costliest tasks."""
        return cost_summary(bus.store, days)
