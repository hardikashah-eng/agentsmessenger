"""Who's doing what: each agent's workload in plain words, and where to move work that's stuck.

An owner with several agents needs to see at a glance which agent is swamped, which is idle, and
which has work sitting untouched. The home page listed agents (connected or not) and tasks
(waiting, in progress, done), but not the two together. This view joins them:

- per agent: waiting to start (assigned, not picked up), working, reviewing someone else's work,
  asking you a question, finished and failed in the last 24 hours, and how long its tasks usually
  take from ask to done (median over the last 7 days);
- a status in plain words: Paused, Idle, Busy, Overloaded, or Stuck (work waiting longer than the
  agent's pickup window, or waiting for an agent that has never connected);
- suggestions: move a task that is waiting on a stuck or overloaded agent to one that can do the
  same type of work, is online with room and is under its cost caps (Move refuses a capped agent).
  The owner presses Move; nothing moves by itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI

from .models import AgentRecord, Thread, ThreadState, utcnow
from .router import _matching_cap

if TYPE_CHECKING:
    from .bus import Bus

HUMAN = "human"
BUSY_AT = 1         # open tasks (waiting + working) at which an agent counts as busy
OVERLOADED_AT = 4   # ... and as overloaded
MAX_SUGGESTIONS = 5
NEEDS_HELP = ("Stuck", "Overloaded")  # their own waiting work isn't moving: never suggested to take more


def _minutes(d: timedelta) -> int:
    return max(0, int(d.total_seconds() // 60))


def _usual(minutes: list[float]) -> str | None:
    if not minutes:
        return None
    m = median(minutes)
    if m < 1:
        return "under a minute"
    if m < 90:
        return f"about {round(m)} min"
    if m < 48 * 60:
        return f"about {round(m / 60)} h"
    return f"about {round(m / 1440)} days"


class Workload:
    def __init__(self, bus: "Bus") -> None:
        self.bus = bus
        self.store = bus.store

    def _window(self, a: AgentRecord) -> float:
        return max(self.bus.router.claim_timeout_s, a.pickup_window_s or 0)

    def summary(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or utcnow()
        agents = self.store.list_agents()
        rows: dict[str, dict[str, Any]] = {
            a.id: {"id": a.id, "name": a.name, "paused": a.paused, "online": self.bus.is_online(a, now),
                   "waiting": [], "working": [], "reviewing": 0, "asking_you": 0, "done_24h": 0, "failed_24h": 0,
                   "_durations": []}
            for a in agents}
        threads = self.store.threads_in_states([s.value for s in ThreadState if s not in (ThreadState.done, ThreadState.failed)],
                                               limit=1000)
        recent = [t for t in self.store.list_threads(500) if t.state in (ThreadState.done, ThreadState.failed)]
        for t in threads:
            self._count_live(t, rows, now)
        for t in recent:
            r = rows.get(t.owner or "")
            if not r:
                continue
            age = now - t.updated_at
            if age <= timedelta(hours=24):
                r["done_24h" if t.state == ThreadState.done else "failed_24h"] += 1
            if t.state == ThreadState.done and age <= timedelta(days=7):
                r["_durations"].append((t.updated_at - t.created_at).total_seconds() / 60)

        by_id = {a.id: a for a in agents}
        out = []
        for a in agents:
            r = rows[a.id]
            r["status"], r["why"] = self._status(a, r, now)
            r["usually"] = _usual(r.pop("_durations"))
            r["open"] = len(r["waiting"]) + len(r["working"])
            r["headline"] = self._headline(r)
            out.append(r)
        order = {"Stuck": 0, "Overloaded": 1, "Busy": 2, "Idle": 3, "Paused": 4}
        out.sort(key=lambda r: (order.get(r["status"], 9), -r["open"], r["name"]))
        suggestions = self._suggest(out, by_id, now)
        for r in out:
            for w in r["waiting"]:
                w.pop("_since", None)
        return {"agents": out, "suggestions": suggestions}

    def _count_live(self, t: Thread, rows: dict[str, dict[str, Any]], now: datetime) -> None:
        item = {"thread_id": t.id, "subject": t.subject or "(untitled)", "kind": t.kind}
        if t.state == ThreadState.open and t.assigned_to and not t.owner and t.assigned_to in rows:
            since = t.routing.get("assigned_at")
            start = datetime.fromisoformat(since) if since else t.updated_at
            rows[t.assigned_to]["waiting"].append({**item, "waiting_min": _minutes(now - start), "_since": start})
        elif t.state in (ThreadState.claimed, ThreadState.working) and t.owner in rows:
            rows[t.owner]["working"].append({**item, "for_min": _minutes(now - t.updated_at)})
        elif t.state == ThreadState.verifying:
            v = t.verification
            if v.get("status") == "pending" and v.get("verifier") in rows:
                rows[v["verifier"]]["reviewing"] += 1
        elif t.state == ThreadState.waiting_human and (t.owner or t.assigned_to) in rows:
            rows[t.owner or t.assigned_to]["asking_you"] += 1

    def _status(self, a: AgentRecord, r: dict[str, Any], now: datetime) -> tuple[str, str]:
        n = len(r["waiting"]) + len(r["working"])
        if a.paused:
            return "Paused", f"{n} task{'s' if n != 1 else ''} on hold" if n else "Paused"
        late = [w for w in r["waiting"] if (now - w["_since"]).total_seconds() > self._window(a)]
        if r["waiting"] and a.last_seen is None:
            return "Stuck", "has work but has never connected"
        if late:
            return "Stuck", f"{len(late)} task{'s' if len(late) > 1 else ''} not picked up in time"
        if n >= OVERLOADED_AT:
            return "Overloaded", f"{n} tasks open"
        if n >= BUSY_AT or r["reviewing"]:
            return "Busy", ""
        return "Idle", "ready for work" if r["online"] else "free, but not seen recently"

    @staticmethod
    def _headline(r: dict[str, Any]) -> str:
        parts = []
        if r["working"]:
            parts.append(f"{len(r['working'])} working")
        if r["waiting"]:
            parts.append(f"{len(r['waiting'])} waiting to start")
        if r["reviewing"]:
            parts.append(f"{r['reviewing']} reviewing")
        if r["asking_you"]:
            parts.append(f"{r['asking_you']} asking you")
        if r["done_24h"] or r["failed_24h"]:
            parts.append(f"{r['done_24h']} done today" + (f", {r['failed_24h']} failed" if r["failed_24h"] else ""))
        if r["usually"]:
            parts.append(f"usually {r['usually']}")
        return " · ".join(parts) or "Nothing on its plate"

    def _suggest(self, rows: list[dict[str, Any]], by_id: dict[str, AgentRecord], now: datetime) -> list[dict[str, Any]]:
        load = {r["id"]: r["open"] for r in rows}
        able: dict[str, bool] = {}  # under its cost caps, at its usual price; Move (assign) refuses a capped agent
        out: list[dict[str, Any]] = []
        for r in rows:
            if r["status"] not in ("Stuck", "Overloaded"):
                continue
            # Tasks nobody has started: the stuck ones first, then the longest waiting.
            for w in sorted(r["waiting"], key=lambda w: w["_since"]):
                t = self.store.get_thread(w["thread_id"])
                if t is None:
                    continue
                tried = set(t.routing.get("tried", []))
                best = None
                for cand in rows:
                    a = by_id[cand["id"]]
                    if cand["status"] in NEEDS_HELP:  # its own waiting work isn't getting done: no room for more
                        continue
                    if a.id == r["id"] or a.paused or not cand["online"] or a.id == t.creator or a.id in tried:
                        continue
                    if load[a.id] >= BUSY_AT + 1:
                        continue
                    if a.id not in able:
                        able[a.id] = self.bus.can_take_work(a, a.cost_hint_usd, now)
                    if not able[a.id]:
                        continue
                    can = (t.capability in a.capabilities) if t.capability else False
                    if not can and _matching_cap(a, t.kind or "general"):
                        can = True
                    if can and (best is None or load[a.id] < load[best.id]):
                        best = a
                if best is None:
                    continue
                n = load[best.id]
                room = "is free" if n == 0 else f"has room ({n} open task{'s' if n != 1 else ''})"
                load[best.id] += 1
                out.append({"thread_id": t.id, "subject": w["subject"], "from": r["name"], "to": best.name,
                            "why": f"{r['name']} is {r['status'].lower()} ({r['why']}); {best.name} {room} and can do "
                                   f"{t.kind or 'this'} work"})
                if len(out) >= MAX_SUGGESTIONS:
                    return out
        return out


def mount_workload(app: FastAPI, bus: "Bus", observer_auth: Any) -> Workload:
    wl = Workload(bus)

    @app.get("/v1/observe/workload", dependencies=[Depends(observer_auth)])
    def workload() -> dict[str, Any]:
        """Each agent's workload in plain words, and tasks worth moving to a free agent."""
        return wl.summary()

    return wl


__all__ = ["Workload", "mount_workload"]
