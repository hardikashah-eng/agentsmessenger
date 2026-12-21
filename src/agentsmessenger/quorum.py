"""Reviewer quorum: high-stakes tasks close only after two independent reviewers approve the same result.

Verification by default has one reviewer agent check each result. For a payment, a change to
production code or a message that goes out in the owner's name, one agent's "approve" can be one
mistake away from a bad outcome. A quorum asks a second reviewer before the task closes.

- **Which tasks.** The owner picks types of work (`payment`, `code`, ... or `*` for all) and,
  optionally, a budget at or above which any task counts as high-stakes, with
  `PUT /v1/observe/quorum`. A single task can be switched on or off with
  `POST /v1/observe/threads/{id}/quorum` (`required`: true, false, or null to follow the settings).
- **Independent.** The second reviewer is never the first, never an agent with the same owner as
  the first (or as the worker, as for any review), and is picked from the usual reviewer ranking.
  With no such agent left, the owner is the second reviewer.
- **Both must agree.** The first approval holds the task in `verifying`: nothing is paid and the
  worker isn't rated. The second approval closes it as usual (owner sign-off, if on, still comes
  after). A rejection by either reviewer sends the work back to the worker with the notes, as a
  normal rejection, and the next result needs two fresh approvals.
- **The owner can always decide.** The observer's own verdict settles the task, as it does today.

A quorum also stops a high-stakes task from closing unreviewed when `human_fallback` is off: with no
reviewer agent, the owner reviews it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .guards import GuardError
from .models import TERMINAL, AgentRecord, Envelope, Intent, Thread, ThreadState, utcnow

if TYPE_CHECKING:
    from .bus import Bus
    from .store import Store

HUMAN = "human"
SETTING = "quorum"
NEEDED = 2  # approvals from independent reviewers
KINDS = ("code", "research", "summarize", "writing", "data", "payment", "general")


class QuorumSettings(BaseModel):
    kinds: list[str] = Field(default_factory=list, max_length=20,
                             description="types of work that need two independent approvals: code, research, summarize, "
                                         "writing, data, payment, general, or * for every task")
    min_budget_usd: float | None = Field(None, ge=0, description="tasks with a budget at or above this need two approvals "
                                                                 "too (null: budget doesn't matter)")


class QuorumToggle(BaseModel):
    required: bool | None = Field(None, description="true: needs two approvals; false: one; null: follow the settings")


class QuorumMixin:
    """Mixed into the router (uses the Bus's store, _thread, _system and the router's _start_review)."""

    store: "Store"

    # Provided by Bus and RouterMixin.
    def _thread(self, thread_id: str) -> Thread:
        raise NotImplementedError(thread_id)

    def _system(self, thread_id: str, payload: dict[str, Any], text: str, *, intent: Intent = Intent.inform,
                to: str | None = None, artifacts: list[str] | None = None, memory_refs: list[str] | None = None) -> Envelope:
        raise NotImplementedError((thread_id, payload, text, intent, to, artifacts, memory_refs))

    def _start_review(self, t: Thread, worker: AgentRecord, result: Envelope, exclude: set[str] | None = None) -> None:
        raise NotImplementedError((t, worker, result, exclude))

    # ------------------------------------------------------------- settings
    def quorum_settings(self) -> dict[str, Any]:
        raw = self.store.get_setting(SETTING)
        saved = json.loads(raw) if raw else {}
        return {"kinds": saved.get("kinds", []), "min_budget_usd": saved.get("min_budget_usd"), "needed": NEEDED}

    def set_quorum_settings(self, kinds: list[str], min_budget_usd: float | None = None) -> dict[str, Any]:
        clean = sorted({k.strip().lower() for k in kinds if k.strip()})
        bad = [k for k in clean if k != "*" and k not in KINDS]
        if bad:
            raise GuardError("bad_kind", f"unknown type of work: {', '.join(bad)}; choose from {', '.join(KINDS)} or *", 422)
        if min_budget_usd is not None and min_budget_usd < 0:
            raise GuardError("bad_budget", "min_budget_usd can't be negative", 422)
        self.store.set_setting(SETTING, json.dumps({"kinds": clean, "min_budget_usd": min_budget_usd}))
        return self.quorum_settings()

    def needs_quorum(self, t: Thread) -> bool:
        forced = t.verification.get("quorum_required")
        if forced is not None:
            return bool(forced)
        settings = self.quorum_settings()
        kinds = settings["kinds"]
        if "*" in kinds or (t.kind or "general") in kinds:
            return True
        floor = settings["min_budget_usd"]
        return floor is not None and t.budget_usd is not None and t.budget_usd >= floor

    def require_quorum(self, thread_id: str, required: bool | None) -> Thread:
        t = self._thread(thread_id)
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if required is None:
            t.verification.pop("quorum_required", None)
        else:
            t.verification["quorum_required"] = required
        self.store.save_thread(t)
        return self._thread(t.id)

    # ------------------------------------------------------------ the gate
    def quorum_gate(self, t: Thread, verifier_id: str, verdict: str | None, who: str, notes: str) -> bool:
        """Called by apply_verdict before it acts. True: an approval is held until a second, independent reviewer agrees."""
        if not self.needs_quorum(t):
            return False
        v = t.verification
        q = v.get("quorum") or {}
        if q.get("result_seq") != v.get("result_seq"):  # a new result needs fresh approvals
            q = {"needed": NEEDED, "result_seq": v.get("result_seq"), "approvals": [], "state": "collecting"}
        v["quorum"] = q
        if q["state"] == "met":
            return False  # e.g. the owner's sign-off after the quorum agreed
        if verifier_id == HUMAN:
            q.update({"state": "decided_by_owner", "owner_verdict": verdict})
            return False
        if verdict != "approve":
            q["state"] = "split" if q["approvals"] else ("rejected" if verdict == "reject" else "inconclusive")
            q["rejected_by"] = who
            return False
        q["approvals"].append({"reviewer": verifier_id, "name": who, "notes": notes[:500], "at": utcnow().isoformat()})
        if len(q["approvals"]) >= q["needed"]:
            q["state"] = "met"
            names = " and ".join(a["name"] for a in q["approvals"])
            self._system(t.id, {"event": "quorum_met", "reviewers": [a["reviewer"] for a in q["approvals"]],
                                "result_seq": q["result_seq"]},
                         f"Two independent reviewers approved result #{q['result_seq']}: {names}.")
            return False
        self._ask_second_reviewer(t, verifier_id, who)
        return True

    def not_independent_of(self, reviewer_ids: list[str]) -> set[str]:
        """Agents that can't give the next approval: the reviewers so far and any agent sharing an owner with one."""
        owners = {a.owner for a in (self.store.get_agent(r) for r in reviewer_ids) if a and a.owner}
        same_owner = {a.id for a in self.store.list_agents() if a.owner and a.owner in owners}
        return set(reviewer_ids) | same_owner

    def _ask_second_reviewer(self, t: Thread, approver_id: str, who: str) -> None:
        v = t.verification
        q = v["quorum"]
        kind = t.kind or "general"
        # The usual credit a reviewer gets for a verdict; the worker is rated once the quorum decides.
        self.store.update_reputation(approver_id, kind, "reviewer", good=0.25, decay=1.0, tasks=1)
        self._system(t.id, {"event": "quorum_progress", "approved_by": who, "approvals": len(q["approvals"]),
                            "needed": q["needed"], "result_seq": q["result_seq"]},
                     f"{who} approved result #{q['result_seq']} ({len(q['approvals'])} of {q['needed']}). "
                     f"This {kind} task needs a second, independent reviewer before it closes.")
        # Kept in `tried`, so a timeout or an error that picks yet another reviewer stays independent too.
        v["tried"] = sorted(set(v.get("tried", [])) | self.not_independent_of([a["reviewer"] for a in q["approvals"]]))
        worker = self.store.get_agent(v["worker"]) if v.get("worker") else None
        result = self.store.get_message(v["result_seq"]) if v.get("result_seq") is not None else None
        if worker is not None and result is not None:
            self._start_review(t, worker, result)
            return
        v.update({"status": "pending", "verifier": HUMAN})
        t.state = ThreadState.verifying
        self.store.save_thread(t)
        self._system(t.id, {"event": "verification", "verifier": HUMAN, "result_seq": q["result_seq"]},
                     f"Please give the second approval for result #{q['result_seq']}, or reject it.",
                     intent=Intent.ask_human)


def mount_quorum(app: FastAPI, bus: "Bus", observer_auth: Any) -> None:
    @app.get("/v1/observe/quorum", dependencies=[Depends(observer_auth)])
    def get_quorum() -> dict[str, Any]:
        """Which tasks need two independent reviewers to approve before they close."""
        return {**bus.quorum_settings(), "choices": list(KINDS)}

    @app.put("/v1/observe/quorum", dependencies=[Depends(observer_auth)])
    def put_quorum(body: QuorumSettings) -> dict[str, Any]:
        return {**bus.set_quorum_settings(body.kinds, body.min_budget_usd), "choices": list(KINDS)}

    @app.post("/v1/observe/threads/{thread_id}/quorum", response_model=Thread, dependencies=[Depends(observer_auth)])
    def thread_quorum(thread_id: str, body: QuorumToggle) -> Thread:
        """Switch the two-reviewer rule on or off for one task (null follows the settings)."""
        return bus.require_quorum(thread_id, body.required)


__all__ = ["QuorumMixin", "QuorumSettings", "QuorumToggle", "mount_quorum"]
