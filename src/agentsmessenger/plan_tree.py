"""A split request as a tree, for the owner's home page and the thread view. Read-only.

The planner keeps a plan on its parent thread's blackboard: the request, its steps (each with the step
thread it sent) and the merge thread. This module reads that, plus each step thread, and says in plain
words where every piece stands: who has it, its status, what it waits for, what it cost and when it last
changed. It never changes a plan, a thread or a message.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .bus import HUMAN, Bus, NotFound
from .costs import money
from .models import Envelope, Intent, Thread, ThreadState

# Statuses the page shows, in the order a step moves through them, with the words the owner reads.
STATUSES = {
    "queued": "Queued",
    "working": "Working",
    "in_review": "In review",
    "sent_back": "Sent back",
    "waiting_on_owner": "Waiting on you",
    "paused": "Paused",
    "done": "Done",
    "failed": "Failed",
    "skipped": "Skipped",
}
# The planner's stored step states (planner.WAITING, SENT, DONE, FAILED, SKIPPED, NO_AGENT). They are a
# stored format, kept here as strings so this module doesn't import the planner, which imports it.
STEP_STATES = ("waiting", "sent", "done", "failed", "skipped", "no_agent")
NOTE_CLIP = 600
ANSWER_CLIP = 2000
SCAN = 200  # recent threads looked at when listing plans


def _clip(s: str | None, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def _review_requests(t: Thread) -> set[int]:
    """Seqs of the router's review requests in t. A result that answers one is a reviewer's verdict on the work."""
    return {int(seq) for seq, m in (t.routing.get("messages") or {}).items() if m.get("kind") == "verification"}


def _result_text(env: Envelope) -> str:
    """A result's words, as planner.result_text gives them: its text, else a text field of its payload, else the payload."""
    if env.text:
        return env.text
    named = [env.payload[k] for k in ("result", "answer", "summary", "text") if isinstance(env.payload.get(k), str)]
    return named[0] if named else json.dumps(env.payload, default=str)


class _Reader:
    """Looks up names and threads once per tree."""

    def __init__(self, bus: Bus) -> None:
        self.store = bus.store
        self.names = {a.id: a.name for a in self.store.list_agents()}
        self.names[HUMAN] = "you"

    def name(self, agent_id: str | None) -> str | None:
        return self.names.get(agent_id, agent_id) if agent_id else None

    def thread(self, thread_id: str | None) -> Thread | None:
        return self.store.get_thread(thread_id) if thread_id else None

    def last_result(self, t: Thread) -> str:
        """The newest result in the thread, as the planner will record it: the work, never a reviewer's verdict.

        Read newest first over the whole thread, so a long thread still shows its latest result."""
        reviews = _review_requests(t)
        for env in self.store.iter_thread_newest_first(t.id):
            if env.intent == Intent.result and env.in_reply_to not in reviews:
                return _result_text(env)
        return ""

    def live(self, child: Thread) -> tuple[str, str]:
        """(status, plain words) for a step or merge thread that is still open, or just closed."""
        st, v = child.state, child.verification
        agent = self.name(child.owner or child.assigned_to)
        if st == ThreadState.done:
            return "done", f"Done by {agent or 'an agent'}"
        if st == ThreadState.failed:
            return "failed", "Didn't work out"
        if st == ThreadState.paused:
            return "paused", "Paused"
        if st == ThreadState.waiting_human:
            return "waiting_on_owner", f"{agent or 'An agent'} has a question for you"
        if st == ThreadState.verifying:
            signoff = v.get("signoff") or {}
            if signoff.get("state") == "waiting":
                return "waiting_on_owner", f"{self.name(signoff.get('reviewer')) or 'A reviewer'} approved it; waiting for your sign-off"
            if v.get("verifier") in (None, HUMAN):
                return "waiting_on_owner", "Waiting for you to check the result"
            return "in_review", f"{agent or 'An agent'} finished; {self.name(v.get('verifier'))} is checking it"
        if v.get("status") == "rejected":
            notes = next((h.get("notes") for h in reversed(v.get("history", [])) if h.get("verdict") == "reject"), "")
            return "sent_back", f"Sent back to {agent or 'the agent'} to revise" + (f": {_clip(notes, 200)}" if notes else "")
        if st in (ThreadState.claimed, ThreadState.working):
            return "working", f"{agent or 'An agent'} is working on it"
        if child.assigned_to:
            return "queued", f"Waiting for {agent} to pick it up"
        return "queued", "Looking for an agent that can do it"


def _step(r: _Reader, s: dict[str, Any], by_n: dict[int, dict[str, Any]]) -> dict[str, Any]:
    child = r.thread(s.get("thread_id"))
    deps = list(s.get("depends_on") or [])
    open_deps = [d for d in deps if by_n.get(d, {}).get("state") != "done"]
    state = s.get("state")
    note = ""
    if state == "waiting":
        status = "queued"
        label = ("Waits for step " + ", ".join(map(str, open_deps))) if open_deps else "Ready to start"
    elif state == "sent" and child is not None:
        status, label = r.live(child)
    elif state == "done":
        status, label, note = "done", f"Done by {r.name(child.owner) if child and child.owner else 'an agent'}", s.get("result") or ""
    elif state == "skipped":
        status, label = "skipped", s.get("result") or "Skipped because an earlier step it needed didn't finish."
    elif state == "no_agent":
        status, label = "failed", s.get("result") or "None of your agents could take this step."
    else:  # failed, or sent with its thread gone
        status, label, note = "failed", "Didn't work out", s.get("result") or ""
    if status == "done" and not note and child is not None:
        note = r.last_result(child)  # finished, but the planner hasn't collected it yet
    return {"n": s["n"], "text": s["text"], "status": status, "status_label": STATUSES[status], "label": label,
            "agent": r.name(child.owner or child.assigned_to) if child else None,
            "depends_on": deps, "waiting_for": open_deps if state == "waiting" else [],
            "cost_usd": round(child.spent_usd, 6) if child else 0.0, "cost": money(child.spent_usd) if child and child.spent_usd > 0 else "",
            "updated_at": _iso(child.updated_at) if child else None, "thread_id": s.get("thread_id"),
            "note": _clip(note, NOTE_CLIP)}


def _answer(r: _Reader, t: Thread, plan: dict[str, Any]) -> dict[str, Any]:
    merge = r.thread(plan.get("merge_thread"))
    out: dict[str, Any] = {"thread_id": plan.get("merge_thread"), "agent": None, "text": "",
                           "cost_usd": round(merge.spent_usd, 6) if merge else 0.0, "updated_at": _iso(merge.updated_at) if merge else None}
    status = plan.get("status")
    if status in ("done", "failed"):
        merged_by = r.name(merge.owner) if merge and merge.owner and merge.state == ThreadState.done else None
        if status == "done":
            label = f"Combined by {merged_by}" if merged_by else "Put together from the step results"
        else:
            done = sum(s.get("state") == "done" for s in plan["steps"])
            label = f"Finished {done} of {len(plan['steps'])} steps"
        out.update(status=status, label=label, agent=merged_by, text=_clip(r.last_result(t), ANSWER_CLIP), updated_at=_iso(t.updated_at))
    elif status == "merging" and merge is not None:
        st, label = r.live(merge)
        out.update(status=st, label=label, agent=r.name(merge.owner or merge.assigned_to))
    else:
        out.update(status="queued", label="Comes together when every step is finished")
    out["status_label"] = STATUSES[out["status"]]
    return out


def plan_tree(bus: Bus, thread_id: str) -> dict[str, Any]:
    """The plan on thread_id as a tree: the request at the root, one child per step, the merged answer last."""
    t = bus.get_thread(thread_id)
    return _tree(_Reader(bus), t)


def _tree(r: _Reader, t: Thread) -> dict[str, Any]:
    plan = t.blackboard.get("plan")
    if not plan:
        raise NotFound(f"thread {t.id!r} is not a plan")
    by_n = {s["n"]: s for s in plan["steps"]}
    steps = [_step(r, s, by_n) for s in plan["steps"]]
    answer = _answer(r, t, plan)
    counts: dict[str, int] = {}
    for s in steps:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    times = [x for x in (_iso(t.updated_at), answer["updated_at"], *(s["updated_at"] for s in steps)) if x]  # all UTC ISO
    # Summed from the pieces, like the planner does, so the root is current between planner ticks.
    spent = round(max(t.spent_usd, sum(s["cost_usd"] for s in steps) + answer["cost_usd"]), 6)
    return {"thread_id": t.id, "subject": t.subject, "request": _clip(plan.get("goal"), NOTE_CLIP), "status": plan.get("status"),
            "state": t.state.value, "cost_usd": spent, "cost": money(spent) if spent > 0 else "", "updated_at": max(times),
            "counts": counts, "steps": steps, "answer": answer}


def plan_trees(bus: Bus, limit: int = 20) -> list[dict[str, Any]]:
    """Trees for the most recently updated plans, newest first."""
    r = _Reader(bus)
    out = []
    for t in bus.store.list_threads(SCAN):
        if t.blackboard.get("plan"):
            out.append(_tree(r, t))
            if len(out) >= limit:
                break
    return out
