"""Cost cap warnings: at 80% of a daily cap, the owner chooses to raise it, hold the agent, or stop for today.

A hard cap (caps.py) stops an agent at its limit. That is safe, but it surprises the owner: the agent goes
quiet mid-afternoon and work queues behind it. A warning a little before the limit lets the owner decide
while there is still room.

- **When.** The first time recorded spend takes an agent to 80% (`AMSG_CAP_WARN_AT`, or `--cap-warn-at`)
  of its daily cap, and the first time all agents together reach 80% of the messenger's daily cap.
  One warning per agent (and one for all agents) per day, however many messages come after it.
- **How it reaches the owner.** It is an ordinary owner decision: a thread waiting on the owner with a
  question (`ask_human`) and three `options`. It shows under "Waiting on you" on the home page, in the
  waiting-on-you notifications, and anywhere else owner decisions show up.
- **The choices.**
  - *Raise*: the daily cap goes up by a step (`AMSG_CAP_RAISE_STEP`, +50% by default), or to an amount
    the owner names ("raise to $5"), through the same `set_agent_caps` / `set_messenger_cap` the caps
    settings API uses.
  - *Hold*: the agent takes no new work or reviews until the owner changes its caps or the day ends.
    Work it already claimed keeps going and can still report cost. Work routed to it that it hasn't
    claimed goes to the next agent.
  - *Stop for today*: the same as reaching the cap now. Costed messages are refused, it takes no work,
    and its unclaimed work moves on. Tomorrow it starts again under its normal cap.
- **Closes itself** when the day resets (the cap it warned about no longer applies) or the owner changes
  that cap in Settings, so a stale question doesn't sit under "Waiting on you". Changing the caps also
  ends a hold or a stop: the owner has acted.

State is one settings row per agent (`cost_cap:warning:agent:<id>`) and one for all agents
(`cost_cap:warning:messenger`); no new table.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .caps import ALL, EPS, MAX_CAP, PREFIX, AgentCapsIn, cap_zone, cost_day, usd
from .models import Envelope, Intent, Thread, ThreadState, utcnow
from .router import SYSTEM

if TYPE_CHECKING:
    from .guards import Guards
    from .store import Store

WARN = PREFIX + "warning:"
RAISE, HOLD, STOP = "raise", "hold", "stop"
STATUS_FOR = {RAISE: "raised", HOLD: "held", STOP: "stopped"}
AMOUNT = re.compile(r"\$?\s*(\d+(?:\.\d+)?)")


def warn_key(subject: str) -> str:
    """subject: an agent id, or ALL for every agent together."""
    return WARN + ("messenger" if subject == ALL else f"agent:{subject}")


def raise_amount(cap: float, step: float) -> float:
    """The suggested raise: the cap plus `step` (0.5 = +50%), rounded up to the cent, at least a cent more."""
    return min(MAX_CAP, max(math.ceil(cap * (1 + step) * 100 - 1e-6) / 100, round(cap + 0.01, 2)))


def parse_choice(text: str, choices: list[dict[str, Any]], option: Any = None) -> tuple[str, float | None] | None:
    """What the owner answered: (raise, amount), (hold, None), (stop, None), or None if it isn't clear.

    A button (`option`, as Slack and other surfaces send) or a typed answer: the exact label, a word
    (raise, hold, stop), or an amount ("raise to $5", "5").
    """
    if isinstance(option, int) and not isinstance(option, bool) and 0 <= option < len(choices):
        c = choices[option]
        return c["action"], c.get("daily_usd")
    said = (text or "").strip()
    for c in choices:
        if said.lower() == c["label"].lower():
            return c["action"], c.get("daily_usd")
    low = said.lower()
    words = set(re.findall(r"[a-z]+", low))
    if words & {"hold", "pause", "wait"}:
        return HOLD, None
    if words & {"stop", "halt"}:
        return STOP, None
    m = AMOUNT.search(low)
    if m:
        return RAISE, float(m.group(1))
    if words & {"raise", "increase"}:
        default = next((c for c in choices if c["action"] == RAISE), None)
        return (RAISE, default["daily_usd"]) if default else None
    return None


class CapWarningMixin:
    """Mixed into Bus, next to CapsMixin (uses its store, guards, caps and _system)."""

    store: "Store"
    guards: "Guards"

    # ------------------------------------------------------------- records
    def cap_warning(self, subject: str, now: datetime | None = None) -> dict[str, Any] | None:
        """Today's warning for an agent (or ALL), whatever its state; None if there was none today."""
        raw = self.store.get_setting(warn_key(subject))
        rec = json.loads(raw) if raw else None
        return rec if rec and rec.get("day") == cost_day(now) else None

    def _save_warning(self, subject: str, rec: dict[str, Any]) -> None:
        self.store.set_setting(warn_key(subject), json.dumps(rec, sort_keys=True))

    def cap_override(self, subject: str, now: datetime | None = None) -> str | None:
        """'hold' or 'stop' when the owner chose that today for this agent (or ALL); otherwise None."""
        rec = self.cap_warning(subject, now)
        status = rec.get("status") if rec else None
        return HOLD if status == "held" else STOP if status == "stopped" else None

    def cap_warnings_today(self, now: datetime | None = None) -> list[dict[str, Any]]:
        day = cost_day(now)
        out = []
        for _, raw in self.store.settings_with_prefix(WARN):
            rec = json.loads(raw)
            if rec.get("day") == day:
                out.append({k: rec.get(k) for k in ("subject", "name", "status", "thread_id", "cap_usd", "spent_usd",
                                                    "raise_to_usd", "at", "decided_at", "note")})
        return out

    # ------------------------------------------------------------- warning
    def warn_at(self) -> float | None:
        at = getattr(self.guards.config, "cap_warn_at", None)
        return at if at is not None and 0 < at <= 1 else None

    def maybe_warn_caps(self, agent: Any, now: datetime | None = None) -> list[str]:
        """After spend is recorded: raise today's warning for this agent, and for all agents, if spend just
        reached the threshold of a daily cap and there's no warning yet today. Returns the new threads."""
        at = self.warn_at()
        if at is None:
            return []
        day = cost_day(now)
        out = []
        caps = self.agent_caps(agent.id)
        cap = caps["daily_usd"]
        if cap is not None and cap > EPS:
            spent = self.store.spent_on(agent.id, day)
            if spent >= at * cap - EPS and self.cap_warning(agent.id, now) is None:
                out.append(self._raise_warning(agent.id, agent.name, cap, spent, now))
        m_cap = self.messenger_cap()
        if m_cap is not None and m_cap > EPS:
            m_spent = self.store.spent_on(ALL, day)
            if m_spent >= at * m_cap - EPS and self.cap_warning(ALL, now) is None:
                out.append(self._raise_warning(ALL, "Your agents", m_cap, m_spent, now))
        return out

    def _choices(self, cap: float, capped: bool) -> list[dict[str, Any]]:
        to = raise_amount(cap, getattr(self.guards.config, "cap_raise_step", 0.5) or 0.5)
        out = [{"label": f"Raise to {usd(to)}", "action": RAISE, "daily_usd": to}]
        if not capped:  # at the cap it already takes no new work: holding adds nothing
            out.append({"label": "Hold new work", "action": HOLD})
        out.append({"label": "Stop for today", "action": STOP})
        return out

    @staticmethod
    def _question(subject: str, name: str, cap: float, spent: float, choices: list[dict[str, Any]]) -> str:
        pct = int(min(spent / cap, 9.99) * 100 + 1e-9)
        whose = "today's cost cap for all agents" if subject == ALL else "its daily cost cap"
        verb = "have" if subject == ALL else "has"
        at_cap = spent >= cap - EPS
        head = (f"{name} {verb} reached {whose} of {usd(cap)} (spent {usd(spent)})." if at_cap else
                f"{name} {verb} spent {usd(spent)} of {whose} ({usd(cap)}, {pct}%).")
        what = {RAISE: choices[0]["label"],
                HOLD: "Hold new work (nothing new starts until you change the cap; work in progress finishes)",
                STOP: "Stop for today (as if the cap were reached now)"}
        options = [what[c["action"]] for c in choices]
        listed = ", ".join(options[:-1]) + ", or " + options[-1] if len(options) > 2 else " or ".join(options)
        return (f"{head} Choose: {listed}. Daily caps reset at midnight ({cap_zone()}). "
                "You can also reply with an amount, like \"raise to $5\".")

    def _raise_warning(self, subject: str, name: str, cap: float, spent: float, now: datetime | None) -> str:
        prior = self._stored_warning(subject)
        if prior and prior.get("day") != cost_day(now):
            self._close_warning(subject, prior, "A new day started and daily caps reset, so this no longer needs an answer.",
                                "expired", delete=True)
        capped = spent >= cap - EPS
        choices = self._choices(cap, capped)
        subject_line = (f"Spending: your agents are at {usd(spent)} of today's {usd(cap)} cap" if subject == ALL else
                        f"Spending: {name} is at {usd(spent)} of its {usd(cap)} daily cap")
        t = self.store.create_thread(subject=subject_line, creator=SYSTEM, capability=None, budget_usd=None, deadline=None)
        t.blackboard["cap_warning"] = {"subject": subject, "day": cost_day(now)}
        t.state = ThreadState.waiting_human
        self.store.save_thread(t)
        q = self._system(t.id, {"event": "cost_cap_warning", "agent": None if subject == ALL else subject,
                                "scope": "messenger" if subject == ALL else "agent", "cap_usd": cap,
                                "spent_usd": round(spent, 6), "day": cost_day(now), "options": choices},
                         self._question(subject, name, cap, spent, choices), intent=Intent.ask_human)
        self._save_warning(subject, {"subject": subject, "name": name, "day": cost_day(now), "status": "open",
                                     "thread_id": t.id, "question_seq": q.seq, "cap_usd": cap, "spent_usd": round(spent, 6),
                                     "raise_to_usd": choices[0]["daily_usd"], "choices": choices,
                                     "at": (now or utcnow()).isoformat()})
        return t.id

    def _stored_warning(self, subject: str) -> dict[str, Any] | None:
        raw = self.store.get_setting(warn_key(subject))
        return json.loads(raw) if raw else None

    def _close_warning(self, subject: str, rec: dict[str, Any], note: str, status: str, delete: bool = False) -> None:
        """Close an open warning's thread with a note, and record why. Decided warnings keep their thread."""
        if rec.get("status") == "open":
            t = self.store.get_thread(rec["thread_id"])
            if t is not None and t.state == ThreadState.waiting_human:
                t.state = ThreadState.done
                self.store.save_thread(t)
                self._system(t.id, {"event": "cost_cap_warning_closed", "reason": status}, note)
        if delete:
            self.store.delete_setting(warn_key(subject))
        else:
            rec.update({"status": status, "decided_at": utcnow().isoformat(), "note": note})
            self._save_warning(subject, rec)

    # ------------------------------------------------- closing on their own
    def cap_settings_changed(self, subject: str, now: datetime | None = None) -> None:
        """The owner changed this cap in Settings (or through the API): today's open warning no longer needs an
        answer, and a hold or stop they chose ends, since they've now acted on it."""
        rec = self.cap_warning(subject, now)
        if not rec:
            return
        if rec["status"] == "open":
            self._close_warning(subject, rec, "You changed the cap in Settings, so this no longer needs an answer.", "closed")
        elif rec["status"] in ("held", "stopped"):
            rec.update({"status": "released", "released_at": (now or utcnow()).isoformat()})
            self._save_warning(subject, rec)

    def close_stale_cap_warnings(self, now: datetime | None = None) -> list[str]:
        """Warnings from an earlier day: close the open ones and forget them all (holds and stops end with the
        day too). The server runs this with its other ticks."""
        day = cost_day(now)
        closed = []
        for key, raw in self.store.settings_with_prefix(WARN):
            rec = json.loads(raw)
            if rec.get("day") == day:
                continue
            if rec.get("status") == "open":
                closed.append(rec["thread_id"])
            subject = ALL if key == warn_key(ALL) else key[len(WARN + "agent:"):]
            self._close_warning(subject, rec, "A new day started and daily caps reset, so this no longer needs an answer.",
                                "expired", delete=True)
        return closed

    # ------------------------------------------------------------- answers
    def is_cap_warning(self, t: Thread) -> bool:
        return bool(t.blackboard.get("cap_warning"))

    def on_cap_warning_answer(self, t: Thread, env: Envelope, now: datetime | None = None) -> None:
        """The owner answered a warning (home page, notification reply, Slack button): apply it and close it."""
        subject = t.blackboard["cap_warning"]["subject"]
        rec = self._stored_warning(subject)
        if not rec or rec.get("thread_id") != t.id or rec.get("status") != "open" or rec.get("day") != cost_day(now):
            t.state = ThreadState.done
            self.store.save_thread(t)
            self._system(t.id, {"event": "cost_cap_warning_closed", "reason": "stale"},
                         "This warning is from an earlier day or was already settled, so nothing was changed.")
            return
        payload = env.payload or {}
        choice = parse_choice(str(payload.get("answer") or env.text or ""), rec["choices"], payload.get("option"))
        problem = None
        if choice is None:
            problem = "I couldn't tell which you meant."
        elif choice[0] == RAISE and (choice[1] is None or not rec["cap_usd"] + EPS < choice[1] <= MAX_CAP):
            problem = f"To raise it, name an amount above today's {usd(rec['cap_usd'])}."
        elif choice[0] == HOLD and not any(c["action"] == HOLD for c in rec["choices"]):
            problem = "It's already at its cap and takes no new work; raise it or stop for today."
        if problem:
            t.state = ThreadState.waiting_human
            self.store.save_thread(t)
            rec["retries"] = rec.get("retries", 0) + 1  # a different payload each time, so it never looks like a loop
            q = self._system(t.id, {"event": "cost_cap_warning", "options": rec["choices"], "retry": rec["retries"]},
                             f"{problem} Choose {', '.join(c['label'] for c in rec['choices'])}.", intent=Intent.ask_human)
            rec["question_seq"] = q.seq
            self._save_warning(subject, rec)
            return
        assert choice is not None
        action, amount = choice
        rec.update({"status": STATUS_FOR[action], "decided_at": (now or utcnow()).isoformat()})
        self._save_warning(subject, rec)  # first, so the caps change below isn't taken for a change made elsewhere
        agent = None if subject == ALL else self.store.get_agent(subject)
        name = rec.get("name") or subject
        if action == RAISE:
            assert amount is not None
            if agent is None:
                self.set_messenger_cap(amount)
                note = f"Raised today's cap for all agents to {usd(amount)}."
            else:
                caps = self.agent_caps(agent.id)
                self.set_agent_caps(agent, AgentCapsIn(daily_usd=amount, total_usd=caps["total_usd"]), now)
                note = f"Raised {name}'s daily cap to {usd(amount)}."
            rec["raised_to_usd"] = amount
        elif action == HOLD:
            if agent is not None:
                self.release_assigned_work(agent, f"{name} is on hold at the owner's request")
            note = (f"{'All agents are' if agent is None else name + ' is'} on hold: no new work until you change "
                    f"{'the cap' if agent is None else 'its caps'} in Settings or the day ends. Work in progress finishes.")
        else:
            if agent is not None:
                self.release_assigned_work(agent, f"{name} was stopped for today at the owner's request")
            note = (f"Stopped {'all agents' if agent is None else name} for today, as if the cap were reached. "
                    "Raise the cap in Settings to start again sooner.")
        rec["note"] = note
        self._save_warning(subject, rec)
        t = self.store.get_thread(t.id) or t
        t.state = ThreadState.done
        self.store.save_thread(t)
        self._system(t.id, {"event": "cost_cap_decision", "decision": action, "daily_usd": amount,
                            "scope": "messenger" if agent is None else "agent"}, note)


__all__ = ["CapWarningMixin", "parse_choice", "raise_amount", "warn_key"]
