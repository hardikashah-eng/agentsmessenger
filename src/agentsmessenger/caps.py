"""Hard cost caps: an agent, or all agents together, stop spending at a limit the owner sets.

A thread budget limits one task. Caps limit an agent over time, so a stuck or chatty agent can't run
up a bill across many tasks, and the owner knows the most a day can cost.

- **Caps.** Per agent: a daily cap (`daily_usd`) and an overall cap (`total_usd`). For the whole
  messenger: a daily cap shared by every agent (`PUT /v1/observe/caps`, or `amsg serve --daily-cap`).
  A day runs midnight to midnight in the owner's time zone (`AMSG_TIMEZONE`, the same setting as
  recurring tasks; UTC if unset).
- **Hard.** Spend is what agents report on their messages (`cost_usd`). A message whose cost would take
  the agent past any of its caps is refused (`402 cost_cap_reached`) and not counted, so recorded spend
  never goes over a cap. Messages that cost nothing (an error, a question for the owner) still go through,
  so a capped agent can say it stopped.
- **Stops taking work.** The router doesn't offer work or reviews to a capped agent, or to one whose
  price is more than it has left. A capped agent can't claim or bid. When an agent reaches its own cap,
  the work assigned to it that it hasn't claimed yet goes to the next agent at once, so the owner
  doesn't have to step in. With every capable agent capped, a new request is refused with a plain
  reason (a task breakdown step shows it).
- **Agents can plan.** Work requests the router sends carry `spend_left_usd` when a cap applies, and
  `GET /v1/me/caps` returns an agent's own caps, so an agent can keep its model calls inside the limit.
- **A warning first.** At 80% of a daily cap the owner gets one decision for the day: raise the cap, hold
  the agent (no new work), or stop it for today (cap_warnings.py). A hold or stop shows here as `held` or
  `stopped`, and is honoured by the same checks as a cap.

Caps are set by the owner only: an agent's token can't raise its own cap.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .guards import GuardError, Guards
from .models import AgentRecord, Thread, ThreadState, utcnow

if TYPE_CHECKING:
    from .bus import Bus
    from .router import RouterConfig
    from .store import Store

PREFIX = "cost_cap:"
MESSENGER = PREFIX + "messenger"
ALL = "*"           # the daily spend row for every agent together
EPS = 1e-9
MAX_CAP = 1_000_000.0


def agent_key(agent_id: str) -> str:
    return f"{PREFIX}agent:{agent_id}"


class AgentCapsIn(BaseModel):
    daily_usd: float | None = Field(None, ge=0, le=MAX_CAP, description="most this agent may spend in a day; null: no cap")
    total_usd: float | None = Field(None, ge=0, le=MAX_CAP, description="most this agent may spend in all; null: no cap")


class MessengerCapIn(BaseModel):
    daily_usd: float | None = Field(None, ge=0, le=MAX_CAP,
                                    description="most all agents together may spend in a day; null: no cap")


def cap_zone() -> ZoneInfo:
    """The owner's time zone (AMSG_TIMEZONE, as for recurring tasks); UTC when unset or unknown."""
    try:
        return ZoneInfo(os.environ.get("AMSG_TIMEZONE") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def cost_day(now: datetime | None = None) -> str:
    """The day spend counts toward, YYYY-MM-DD in the owner's time zone."""
    return (now or utcnow()).astimezone(cap_zone()).date().isoformat()


def resets_at(now: datetime | None = None) -> datetime:
    """The next local midnight, when daily caps start again."""
    local = (now or utcnow()).astimezone(cap_zone())
    return datetime.combine(local.date() + timedelta(days=1), time(0), tzinfo=local.tzinfo)


def usd(v: float) -> str:
    """$2.00 for caps; enough digits for sub-cent spend."""
    # Choose after rounding to 4 places, so 0.00999 is shown as $0.01 and never as $0.0100.
    return f"${v:,.2f}" if v == 0 or float(f"{v:.4f}") >= 0.01 else f"${v:.4f}"


class CapsMixin:
    """Mixed into Bus (uses its store, guards, router and reroute)."""

    store: "Store"
    guards: Guards
    router: "RouterConfig"

    # ------------------------------------------------------------- settings
    def messenger_cap(self) -> float | None:
        raw = self.store.get_setting(MESSENGER)
        if raw is not None:
            return json.loads(raw).get("daily_usd")
        return self.guards.config.daily_cap_usd

    def set_messenger_cap(self, daily_usd: float | None) -> float | None:
        self.store.set_setting(MESSENGER, json.dumps({"daily_usd": daily_usd}))
        self.cap_settings_changed(ALL)  # an open 80% warning closes; a hold or stop on all agents ends
        return daily_usd

    def agent_caps(self, agent_id: str) -> dict[str, float | None]:
        raw = self.store.get_setting(agent_key(agent_id))
        caps = json.loads(raw) if raw else {}
        return {"daily_usd": caps.get("daily_usd"), "total_usd": caps.get("total_usd")}

    def set_agent_caps(self, agent: AgentRecord, body: AgentCapsIn, now: datetime | None = None) -> dict[str, Any]:
        if body.daily_usd is None and body.total_usd is None:
            self.store.delete_setting(agent_key(agent.id))
        else:
            self.store.set_setting(agent_key(agent.id), json.dumps(body.model_dump()))
        self.cap_settings_changed(agent.id, now)  # an open 80% warning closes; a hold or stop ends
        st = self.cap_status(agent, now)
        if st["capped"] and st["limited_by"] != "messenger":
            self.release_assigned_work(agent, st["reason"])  # the owner just lowered it below today's spend
        return self.cap_status(agent, now)

    def _any_caps(self) -> bool:
        return self.guards.config.daily_cap_usd is not None or bool(self.store.settings_with_prefix(PREFIX))

    # --------------------------------------------------------------- status
    def cap_status(self, agent: AgentRecord, now: datetime | None = None) -> dict[str, Any]:
        """What an agent may still spend, which cap binds, and a plain-language reason when it is capped."""
        day = cost_day(now)
        caps = self.agent_caps(agent.id)
        spent_today = self.store.spent_on(agent.id, day)
        spent_total = float(self.store.stats(agent.id)["cost_usd"])
        m_cap = self.messenger_cap()
        m_spent = self.store.spent_on(ALL, day)
        limits: list[tuple[float, str]] = []
        if caps["daily_usd"] is not None:
            limits.append((caps["daily_usd"] - spent_today, "daily"))
        if caps["total_usd"] is not None:
            limits.append((caps["total_usd"] - spent_total, "total"))
        if m_cap is not None:
            limits.append((m_cap - m_spent, "messenger"))
        left, which = min(limits, key=lambda x: x[0]) if limits else (None, None)
        # The owner's answer to an 80% warning (cap_warnings.py): stop is the same as reaching the cap now.
        everyone, this_one = self.cap_override(ALL, now), self.cap_override(agent.id, now)
        stopped = "stop" in (everyone, this_one)
        if stopped:
            left, which = 0.0, "messenger" if everyone == "stop" else "stopped"
        held = not stopped and "hold" in (everyone, this_one)
        capped = left is not None and left <= EPS
        reason = {
            "daily": f"{agent.name} reached its daily cost cap of {usd(caps['daily_usd'] or 0)}; "
                     "it takes work again tomorrow, or raise its cap",
            "total": f"{agent.name} reached its overall cost cap of {usd(caps['total_usd'] or 0)}; raise its cap to use it again",
            "messenger": f"Your agents reached today's spending cap of {usd(m_cap or 0)}; "
                         "work starts again tomorrow, or raise the cap",
            "stopped": f"{agent.name} was stopped for today at your request; it takes work again tomorrow, or raise its cap",
        }.get(which or "", "") if capped else ""
        if stopped and which == "messenger":
            reason = "You stopped all agents for today; work starts again tomorrow, or raise the cap"
        elif held and not capped:
            reason = (f"{agent.name} is on hold at your request: it finishes what it has but takes no new work "
                      "until you change its caps or the day ends") if this_one == "hold" else \
                "You put all agents on hold: they finish what they have but take no new work until you change the cap or the day ends"
        return {"agent": agent.id, "name": agent.name, "day": day, "resets_at": resets_at(now).isoformat(),
                "daily_usd": caps["daily_usd"], "total_usd": caps["total_usd"],
                "spent_today_usd": round(spent_today, 6), "spent_total_usd": round(spent_total, 6),
                "messenger_daily_usd": m_cap, "messenger_spent_today_usd": round(m_spent, 6),
                "left_usd": None if left is None else round(max(left, 0.0), 6), "limited_by": which,
                "capped": capped, "held": held and not capped,
                "held_by": ("agent" if this_one == "hold" else "messenger") if held and not capped else None,
                "stopped": stopped, "reason": reason}

    def spend_left(self, agent: AgentRecord, now: datetime | None = None) -> float | None:
        """Dollars the agent may still spend before a cap; None when no cap applies."""
        if not self._any_caps():
            return None
        return self.cap_status(agent, now)["left_usd"]

    def can_take_work(self, agent: AgentRecord, price_usd: float | None = None, now: datetime | None = None) -> bool:
        """False when the agent is at a cap or on hold, or its price for this work is more than it has left."""
        if not self._any_caps():
            return True
        st = self.cap_status(agent, now)
        if st["held"]:
            return False
        left = st["left_usd"]
        if left is None:
            return True
        if left <= EPS:
            return False
        return price_usd is None or price_usd <= left + EPS

    # ---------------------------------------------------------- enforcement
    def check_spend(self, agent: AgentRecord, cost_usd: float, now: datetime | None = None) -> None:
        """Before a message is stored: refuse it if its cost would take the agent past a cap."""
        if cost_usd <= 0 or not self._any_caps():
            return
        st = self.cap_status(agent, now)
        if st["left_usd"] is None or cost_usd <= st["left_usd"] + EPS:
            return
        if st["stopped"]:
            raise GuardError("cost_cap_reached", f"{st['reason']}. This message costs {usd(cost_usd)}; it was not sent", 402)
        which = st["limited_by"]
        cap = {"daily": st["daily_usd"], "total": st["total_usd"], "messenger": st["messenger_daily_usd"]}[which]
        what = {"daily": f"{agent.name}'s daily cost cap", "total": f"{agent.name}'s overall cost cap",
                "messenger": "today's spending cap for all agents"}[which]
        raise GuardError("cost_cap_reached",
                         f"this message costs {usd(cost_usd)}, which would go over {what} of {usd(cap or 0)} "
                         f"({usd(st['left_usd'])} left); it was not sent", 402)

    def record_spend(self, agent: AgentRecord, cost_usd: float, now: datetime | None = None) -> None:
        """After a message is stored: count its cost toward today's caps; hand off queued work if now capped."""
        if cost_usd <= 0:
            return
        self.store.add_spend(agent.id, cost_day(now), cost_usd)
        if not self._any_caps():
            return
        st = self.cap_status(agent, now)
        if st["capped"] and st["limited_by"] != "messenger":
            self.release_assigned_work(agent, st["reason"])
        self.maybe_warn_caps(agent, now)  # at 80% of a daily cap: one decision for the owner, once a day

    def release_assigned_work(self, agent: AgentRecord, reason: str) -> list[str]:
        """Work routed to a capped agent that it hasn't claimed goes to the next agent now, not after the
        claim timeout. With the whole messenger capped nothing moves: every agent is in the same place."""
        if not self.router.enabled:
            return []
        moved = []
        for t in self.store.check_in_threads(agent.id, [ThreadState.open.value]):
            if t.assigned_to == agent.id and t.owner is None and t.routing.get("request_seq") \
                    and t.market.get("status") != "open":
                self.reroute(t, reason)
                moved.append(t.id)
        return moved

    def refuse_capped_claim(self, agent: AgentRecord, t: Thread) -> None:
        """A capped agent can't claim. If the work was routed to it, it moves on first."""
        if not self._any_caps():
            return
        st = self.cap_status(agent)
        if not st["capped"] and not st["held"]:
            return
        moves = st["held_by"] == "agent" if st["held"] else st["limited_by"] != "messenger"
        if moves and t.assigned_to == agent.id and t.owner is None \
                and t.routing.get("request_seq") and self.router.enabled:
            self.reroute(t, st["reason"])
        raise GuardError("cost_cap_reached", st["reason"] + ".", 402)

    def capped_out_reason(self, offers: list[dict[str, Any]]) -> str | None:
        """When every offer is blocked by a cap: one sentence saying so (None if a cap isn't the reason)."""
        if not offers or not self._any_caps():
            return None
        blocked = [o for o in offers if not self.can_take_work(o["agent"], o.get("price_usd"))]
        if len(blocked) < len(offers):
            return None
        m_cap = self.messenger_cap()
        everyone = self.cap_override(ALL)
        if everyone == "stop":
            return "You stopped all agents for today. Raise the cap, or this can run tomorrow."
        if m_cap is not None and self.store.spent_on(ALL, cost_day()) >= m_cap - EPS:
            return f"Your agents reached today's spending cap of {usd(m_cap)}. Raise it, or this can run tomorrow."
        if everyone == "hold":
            return "You put all agents on hold. Change the cap to let them work again, or this can run tomorrow."
        names = ", ".join(sorted(o["agent"].name for o in blocked)[:5])
        held = any(self.cap_status(o["agent"])["held"] for o in blocked)
        return (f"Every agent that can do this has reached a cost cap{' or is on hold' if held else ''} ({names}). "
                "Raise a cap, or this can run tomorrow.")

    # ------------------------------------------------------------- overview
    def caps_overview(self, now: datetime | None = None) -> dict[str, Any]:
        day = cost_day(now)
        m_cap = self.messenger_cap()
        m_spent = self.store.spent_on(ALL, day)
        agents = [self.cap_status(a, now) for a in self.store.list_agents()]
        return {"day": day, "time_zone": str(cap_zone()), "resets_at": resets_at(now).isoformat(),
                "messenger": {"daily_usd": m_cap, "spent_today_usd": round(m_spent, 6),
                              "left_usd": None if m_cap is None else round(max(m_cap - m_spent, 0.0), 6),
                              "capped": m_cap is not None and m_spent >= m_cap - EPS or self.cap_override(ALL, now) == "stop",
                              "held": self.cap_override(ALL, now) == "hold"},
                "agents": agents, "capped": [a["name"] for a in agents if a["capped"]],
                "held": [a["name"] for a in agents if a["held"]], "warnings": self.cap_warnings_today(now)}


def mount_caps(app: FastAPI, bus: "Bus", observer_auth: Any, agent_auth: Any) -> None:
    @app.get("/v1/observe/caps", dependencies=[Depends(observer_auth)])
    def get_caps() -> dict[str, Any]:
        """Today's spend against every cost cap: the whole messenger's and each agent's."""
        return bus.caps_overview()

    @app.put("/v1/observe/caps", dependencies=[Depends(observer_auth)])
    def put_messenger_cap(body: MessengerCapIn) -> dict[str, Any]:
        """Set (or clear, with null) the most all agents together may spend in a day."""
        with bus.state_lock:
            bus.set_messenger_cap(body.daily_usd)
        return bus.caps_overview()

    @app.get("/v1/observe/agents/{agent_ref}/caps", dependencies=[Depends(observer_auth)])
    def get_agent_caps(agent_ref: str) -> dict[str, Any]:
        return bus.cap_status(bus.resolve_agent(agent_ref))

    @app.put("/v1/observe/agents/{agent_ref}/caps", dependencies=[Depends(observer_auth)])
    def put_agent_caps(agent_ref: str, body: AgentCapsIn) -> dict[str, Any]:
        """Set an agent's daily and overall caps (null clears one). Work it hasn't claimed moves on if it's now capped."""
        with bus.state_lock:
            return bus.set_agent_caps(bus.resolve_agent(agent_ref), body)

    @app.get("/v1/me/caps", tags=["agents"])
    def my_caps(agent: AgentRecord = Depends(agent_auth)) -> dict[str, Any]:
        """Your own caps and what you may still spend today, to keep your model calls inside them."""
        return bus.cap_status(agent)


__all__ = ["AgentCapsIn", "CapsMixin", "MessengerCapIn", "cost_day", "mount_caps"]
