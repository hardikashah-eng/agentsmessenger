"""What the home page shows, in plain words: what's waiting on you, what's in progress,
what's done, how each agent is doing, and what to fix when a connection breaks."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any

from . import capability_cards
from .bus import Bus
from .costs import cost_label, cost_summary
from .models import AgentRecord, Envelope, Intent, Thread, ThreadState, utcnow
from .planner import progress as plan_progress

HUMAN = "human"
# Cloud apps that sign in with OAuth: what the owner calls the app, and what they added there.
OAUTH_APPS = {"dots": ("ChatGPT", "plugin"), "gemini": ("Gemini", "custom app")}
LIVE = (ThreadState.open, ThreadState.claimed, ThreadState.working, ThreadState.verifying, ThreadState.paused)
WAITS_ON_YOU = (ThreadState.waiting_human.value, ThreadState.verifying.value)


def waits_on_you(t: Thread) -> bool:
    """An agent's question for the owner, or a result only the owner checks (or signs off)."""
    return t.state == ThreadState.waiting_human or \
        (t.state == ThreadState.verifying and t.verification.get("verifier") in (None, HUMAN))


def ago(when: datetime | None, now: datetime | None = None) -> str:
    if not when:
        return "never"
    s = int(((now or utcnow()) - when).total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def _text(env: Envelope | None, limit: int = 600) -> str:
    if env is None:
        return ""
    if env.text:
        out = env.text
    elif env.payload:
        out = "; ".join(f"{k}: {v}" for k, v in env.payload.items())
    else:
        out = ""
    return out if len(out) <= limit else out[: limit - 1] + "…"


class Home:
    def __init__(self, bus: Bus) -> None:
        self.bus = bus
        self.store = bus.store

    def _name(self, agent_id: str | None) -> str:
        if not agent_id:
            return "nobody"
        if agent_id == HUMAN:
            return "you"
        a = self.store.get_agent(agent_id)
        return a.name if a else agent_id

    def _last(self, t: Thread, *intents: Intent) -> Envelope | None:
        for env in self.store.iter_thread_newest_first(t.id):
            if env.intent in intents:
                return env
        return None

    def status_line(self, t: Thread) -> str:
        st = t.state
        plan = t.blackboard.get("plan")
        if plan and st in (ThreadState.open, ThreadState.working):
            return plan_progress(plan)
        if st == ThreadState.open:
            if t.assigned_to:
                return f"Waiting for {self._name(t.assigned_to)} to pick it up"
            if t.market.get("status") == "open":
                return "Collecting offers from agents"
            return "Looking for an agent that can do it"
        if st in (ThreadState.claimed, ThreadState.working):
            return f"{self._name(t.owner)} is working on it"
        if st == ThreadState.verifying:
            if t.verification.get("handoff_reason") == "review_deadline":
                return "Work submitted; review deadline passed. Waiting for you to verify."
            v = t.verification.get("verifier")
            so = t.verification.get("signoff") or {}
            if so.get("state") == "waiting" and v == HUMAN:
                return f"{self._name(so.get('reviewer'))} approved it; waiting for your sign-off"
            return "Waiting for you to check the result" if v in (None, HUMAN) else \
                f"{self._name(t.owner)} finished; {self._name(v)} is checking it"
        if st == ThreadState.waiting_human:
            if t.blackboard.get("cap_warning"):
                return "Near a daily cost cap: raise it, hold new work, or stop for today"
            return f"{self._name(t.owner or t.assigned_to)} has a question for you"
        if st == ThreadState.paused:
            return "Paused"
        if st == ThreadState.done:
            return f"Done by {self._name(t.owner)}"
        return "Didn't work out"

    def _row(self, t: Thread) -> dict[str, Any]:
        return {"id": t.id, "subject": t.subject or "(untitled)", "state": t.state.value, "status": self.status_line(t),
                "from": self._name(t.creator), "updated": ago(t.updated_at), "cost_usd": round(t.spent_usd, 6),
                "cost": cost_label(t)}

    def summary(self) -> dict[str, Any]:
        threads = self.store.list_threads(200)
        # What waits on the owner comes from every thread, not only the 200 changed last: the notifier reports
        # each one and links here, and a question that scrolled out of that window would never be answered.
        # Older threads sort after all 200, so newest-first order holds.
        shown = {t.id for t in threads}
        threads += [t for t in self.store.threads_in_states_newest_first(WAITS_ON_YOU) if t.id not in shown and waits_on_you(t)]
        waiting, progress, done = [], [], []
        for t in threads:
            row = self._row(t)
            if t.state == ThreadState.waiting_human:
                q = self._last(t, Intent.ask_human)
                waiting.append({**row, "type": "question", "question": _text(q) or "An agent needs your input."})
            elif waits_on_you(t):
                waiting.append({**row, "type": "approve", "result": _text(self._last(t, Intent.result))})
            elif t.state in LIVE:
                progress.append(row)
            elif len(done) < 15:
                last = self._last(t, Intent.result, Intent.error)
                done.append({**row, "ok": t.state == ThreadState.done, "result": _text(last)})
        week = cost_summary(self.store, 7)
        return {"waiting_on_you": waiting, "in_progress": progress[:30], "done": done,
                "agents": [self.agent_card(a) for a in self.store.list_agents()], "health": self.health(),
                "spend": {"week_usd": week["total_usd"], "today_usd": week["today_usd"], "headline": week["headline"]}}

    # -------------------------------------------------------------- agents
    def agent_card(self, a: AgentRecord) -> dict[str, Any]:
        check = self.check(a)
        return {"id": a.id, "name": a.name, "kind": a.kind, "vendor": a.vendor, "paused": a.paused,
                "skills": a.description, "good_at": capability_cards.plain(a), "last_seen": ago(a.last_seen), "connected": a.last_seen is not None,
                "status": check["status"], "headline": check["items"][0]["text"] if check["items"] else "Working normally"}

    def check(self, a: AgentRecord) -> dict[str, Any]:
        """Plain-language connection check: each item has a level (ok, warn, problem), what's wrong and how to fix it."""
        now = utcnow()
        items: list[dict[str, str]] = []
        cloud = bool(a.pickup_window_s)
        expect = timedelta(seconds=(a.pickup_window_s or 0) * 2 or 600)
        oauth = self.store.oauth_status(a.id)
        pairing = self.store.pending_pairing(a.id)

        if a.paused:
            items.append({"level": "problem", "text": "Paused, so it can't take or send anything.",
                          "fix": "Click Resume when you want it back."})
        if a.last_seen is None:
            if a.kind in OAUTH_APPS and not oauth["ever"]:
                app, thing = OAUTH_APPS[a.kind]
                items.append({"level": "problem", "text": f"{app} hasn't signed in yet.",
                              "fix": f"Add the {thing} in {app} (Connect → {app}) and click Allow on the sign-in page."})
            elif pairing and pairing <= now:
                items.append({"level": "problem", "text": "The connect link expired before it was used.",
                              "fix": "Click 'New connect link' and give the new prompt to the agent."})
            elif pairing:
                items.append({"level": "warn", "text": "Waiting for the agent to use its connect link.",
                              "fix": f"Paste the prompt into the agent. The link works until {pairing:%H:%M} UTC."})
            else:
                items.append({"level": "warn", "text": "Hasn't connected yet.",
                              "fix": "Finish the setup steps for this agent (Connect → pick its type)."})
        elif now - a.last_seen > expect:
            items.append({"level": "warn", "text": f"Hasn't checked in for {ago(a.last_seen, now).replace(' ago', '')}.",
                          "fix": ("Ask it to check in with Agents Messenger, and make sure its recurring task is still on."
                                  if cloud else "Make sure it's running.")})
        # Apps that didn't register the refresh_token grant only ever hold an access token.
        if a.kind in OAUTH_APPS and oauth["ever"] and not (oauth["refresh_valid"] or oauth["access_valid"]):
            app, thing = OAUTH_APPS[a.kind]
            items.append({"level": "problem", "text": f"{app}'s sign-in has expired.",
                          "fix": f"In {app}, remove the Agents Messenger {thing} and add it again."})
        cap = self.bus.cap_status(a, now)
        if cap["capped"]:
            items.append({"level": "warn", "text": f"{cap['reason']}.",
                          "fix": "Raise the cap under Settings, or wait for it to reset." if cap["limited_by"] != "total"
                          else "Raise its overall cap under Settings to use it again."})
        elif cap["held"]:
            items.append({"level": "warn", "text": f"{cap['reason']}.",
                          "fix": "Save its caps under Settings to let it take work again; the hold ends at midnight either way."})
        st = self.store.stats(a.id)
        if st.get("timeouts", 0) >= 2:
            items.append({"level": "warn", "text": f"Missed {int(st['timeouts'])} tasks by not picking them up in time.",
                          "fix": "Have it check in more often, or give it a longer pickup window."})
        todo = self.bus.check_in(a, limit=1, ack=False)["todo"]
        waiting = len(todo["to_claim"]) + len(todo["to_review"])
        if waiting:
            items.append({"level": "warn" if a.last_seen and now - a.last_seen > expect else "ok",
                          "text": f"{waiting} task{'s' if waiting > 1 else ''} waiting for it.",
                          "fix": "It picks these up at its next check-in."})
        level = "problem" if any(i["level"] == "problem" for i in items) else \
            "warn" if any(i["level"] == "warn" for i in items) else "ok"
        if not items:
            items.append({"level": "ok", "text": f"Working normally. Last seen {ago(a.last_seen, now)}.", "fix": ""})
        return {"agent": a.name, "status": level, "items": items}

    # -------------------------------------------------------------- server
    def health(self) -> list[dict[str, str]]:
        """Problems with the server itself that the owner should fix."""
        out = []
        path = self.store.path
        hosted = any(os.environ.get(k) for k in ("RAILWAY_ENVIRONMENT", "RENDER", "FLY_APP_NAME"))
        if path == ":memory:":
            out.append({"level": "problem", "text": "Nothing is being saved: the messenger is running without a database file.",
                        "fix": "Start it with --db or AMSG_DB pointing at a file."})
        elif hosted and not _on_volume(path):
            out.append({"level": "problem", "text": "Your data will be lost the next time the service restarts.",
                        "fix": "In your hosting dashboard, add a volume (persistent disk) mounted at /data, then redeploy."})
        if not (os.environ.get("AMSG_PUBLIC_URL") or public_url_guess()):
            out.append({"level": "warn", "text": "Cloud agents (ChatGPT, Gemini, Muse) may not be able to reach this messenger.",
                        "fix": "Run it on a host with an HTTPS address (see Deploy in the README) or set AMSG_PUBLIC_URL."})
        return out


def public_url_guess() -> str | None:
    """The public HTTPS address on common hosts, when AMSG_PUBLIC_URL isn't set."""
    if os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        return "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    if os.environ.get("RENDER_EXTERNAL_URL"):
        return os.environ["RENDER_EXTERNAL_URL"].rstrip("/")
    if os.environ.get("FLY_APP_NAME"):
        return f"https://{os.environ['FLY_APP_NAME']}.fly.dev"
    return None


def _on_volume(path: str) -> bool:
    d = os.path.dirname(os.path.abspath(path))
    while d and d != "/":
        if os.path.ismount(d):
            return True
        d = os.path.dirname(d)
    return False
