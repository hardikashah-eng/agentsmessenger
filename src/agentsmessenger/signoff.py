"""Owner sign-off: optionally, the owner approves a task before it closes, even after a reviewer agent passed it.

Verification by default has another agent check every result. That is right for most work, but
some work the owner wants to see before it counts as done: a payment, an email that goes out in
their name, a change to production code. Sign-off adds that last step without losing the review.

- **Which tasks.** The owner picks types of work (`payment`, `code`, ... or `*` for all) on the
  Settings page or with `PUT /v1/observe/signoff`. A single task can be switched on or off with
  `POST /v1/observe/threads/{id}/signoff` (`required`: true, false, or null to follow the types).
- **What happens.** When the reviewer agent approves, the task doesn't close. It stays in
  `verifying`, now waiting for the owner, and shows up under "Waiting on you" with the reviewer's
  note. The worker isn't paid and its rating doesn't move yet.
- **The owner decides.** Approve: the task closes, the worker is paid and rated as approved by a
  human (which counts more), and the reviewer gets credit for agreeing. Send back: the work goes
  back to the worker with the note, as a normal rejection, and the reviewer loses a little credit
  for passing it. The next result goes through review and sign-off again.
- **One result at a time.** A sign-off request is for the result the reviewer approved. If the worker
  posts a newer result before the owner decides, the request no longer waits on anyone, and the
  next verdict on that newer result marks it `superseded`: a reject sends the work back as usual, an
  approval asks again for the newer result (or closes it if sign-off is no longer wanted).

With no reviewer agent, the owner already checks every result, so sign-off changes nothing.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .guards import GuardError
from .models import TERMINAL, Intent, Thread, ThreadState, utcnow

if TYPE_CHECKING:
    from .bus import Bus

HUMAN = "human"
SETTING = "signoff_kinds"
KINDS = ("code", "research", "summarize", "writing", "data", "payment", "general")


class SignoffKinds(BaseModel):
    kinds: list[str] = Field(default_factory=list, max_length=20,
                             description="types of work that need your sign-off: code, research, summarize, writing, "
                                         "data, payment, general, or * for every task")


class SignoffToggle(BaseModel):
    required: bool | None = Field(None, description="true: needs your sign-off; false: doesn't; null: follow the types")


class SignoffMixin:
    """Mixed into Bus (uses its store, router and _system)."""

    # ------------------------------------------------------------- settings
    def signoff_kinds(self) -> list[str]:
        raw = self.store.get_setting(SETTING)
        return json.loads(raw) if raw else []

    def set_signoff_kinds(self, kinds: list[str]) -> list[str]:
        clean = sorted({k.strip().lower() for k in kinds if k.strip()})
        bad = [k for k in clean if k != "*" and k not in KINDS]
        if bad:
            raise GuardError("bad_kind", f"unknown type of work: {', '.join(bad)}; choose from {', '.join(KINDS)} or *", 422)
        self.store.set_setting(SETTING, json.dumps(clean))
        return clean

    def needs_signoff(self, t: Thread) -> bool:
        forced = t.verification.get("signoff_required")
        if forced is not None:
            return bool(forced)
        kinds = self.signoff_kinds()
        return "*" in kinds or (t.kind or "general") in kinds

    def require_signoff(self, thread_id: str, required: bool | None) -> Thread:
        t = self._thread(thread_id)
        if t.state in TERMINAL:
            raise GuardError("thread_closed", f"thread is {t.state.value}")
        if required is not True and self.signoff_waiting(t):
            raise GuardError("signoff_waiting", "It's already waiting for your sign-off: approve it or send it back.", 409)
        if required is None:
            t.verification.pop("signoff_required", None)
        else:
            t.verification["signoff_required"] = required
        self.store.save_thread(t)
        return self._thread(t.id)

    @staticmethod
    def signoff_waiting(t: Thread) -> bool:
        """True while the owner's sign-off is still asked for the result now under review."""
        v = t.verification
        so = v.get("signoff") or {}
        live = so.get("state") == "waiting" and t.state == ThreadState.verifying and v.get("status") == "pending"
        return live and v.get("verifier") == HUMAN and so.get("result_seq") == v.get("result_seq")

    # ------------------------------------------------------------ the gate
    def signoff_gate(self, t: Thread, verifier_id: str, verdict: str | None, who: str, notes: str) -> bool:
        """Called by apply_verdict before it acts. True: an agent's approval is held for the owner's sign-off."""
        v = t.verification
        so = v.get("signoff") or {}
        if so.get("state") == "waiting":
            if verifier_id == HUMAN and self.signoff_waiting(t):
                so["state"] = "signed" if verdict == "approve" else "sent_back"
            else:  # a newer result came in: this verdict is about it, not the result the request was for
                so.update({"state": "superseded", "superseded_by": v.get("result_seq")})
            so["decided_at"] = utcnow().isoformat()
            v["signoff"] = so
        if verifier_id == HUMAN:
            return False
        if verdict != "approve" or not self.needs_signoff(t):
            return False
        v["signoff"] = {"state": "waiting", "reviewer": verifier_id, "reviewer_name": who, "notes": notes[:2000],
                        "result_seq": v.get("result_seq"), "at": utcnow().isoformat()}
        v.update({"status": "pending", "verifier": HUMAN})
        t.state = ThreadState.verifying
        self.store.save_thread(t)
        self._system(t.id, {"event": "signoff_requested", "reviewer": who, "result_seq": v.get("result_seq")},
                     f"{who} approved result #{v.get('result_seq')}. You asked to sign off on "
                     f"{t.kind or 'this'} work before it closes: approve it or send it back.",
                     intent=Intent.ask_human)
        return True


def mount_signoff(app: FastAPI, bus: "Bus", observer_auth: Any) -> None:
    @app.get("/v1/observe/signoff", dependencies=[Depends(observer_auth)])
    def get_signoff() -> dict[str, Any]:
        """Types of work that need your sign-off before they close."""
        return {"kinds": bus.signoff_kinds(), "choices": list(KINDS)}

    @app.put("/v1/observe/signoff", dependencies=[Depends(observer_auth)])
    def put_signoff(body: SignoffKinds) -> dict[str, Any]:
        return {"kinds": bus.set_signoff_kinds(body.kinds), "choices": list(KINDS)}

    @app.post("/v1/observe/threads/{thread_id}/signoff", response_model=Thread, dependencies=[Depends(observer_auth)])
    def thread_signoff(thread_id: str, body: SignoffToggle) -> Thread:
        """Switch sign-off on or off for one task (null follows the types you chose)."""
        return bus.require_signoff(thread_id, body.required)


__all__ = ["SignoffMixin", "mount_signoff"]
