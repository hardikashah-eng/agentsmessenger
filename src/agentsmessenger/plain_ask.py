"""The plain-language assign box: say who, how much and by when in the same sentence as the task.

The home page's "Ask your agents" box used to take only the task and a quality/cost dropdown.
Owners naturally write more than that: "@coder fix the login bug by 5pm, under $2", "ask the
researcher to compare A2A libraries, best quality, by Friday". This module reads those phrases,
shows a preview of what will happen before anything is sent ("Goes to coder · checked by another
agent · up to $2.00 · due today 5:00 PM"), and sends the task with the agent, budget, deadline and
preference set.

It is deliberately small and predictable: fixed phrases, no model. Anything it doesn't recognise
stays in the task text for the agent to read, and the preview says exactly what it understood.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .caps import usd
from .guards import GuardError, NotFound
from .models import Address, AgentRecord, EnvelopeIn, Intent, utcnow
from .router import _is_review_cap, _matching_cap, classify

if TYPE_CHECKING:
    from .bus import Bus

HUMAN = "human"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
END_OF_DAY = (17, 0)

PREFER = [
    ("cheapest", r"\b(cheapest|as cheap as possible|cheaply|low[- ]cost|on a budget)\b"),
    ("quality", r"\b(best quality|high[- ]quality|carefully|thorough(?:ly)?|take your time)\b"),
    ("fastest", r"\b(asap|as soon as possible|urgent(?:ly)?|quickly|right away|fastest)\b"),
]
BUDGET = re.compile(r"\b(?:under|below|budget(?: of)?|max(?:imum)?|at most|up to|no more than|less than)\s*"
                    r"(?:\$\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*(?:usd|dollars?)\b)"  # "$2" or "2 dollars"
                    # not the start of a longer amount: "$1.500", "$2k" or "$5 million" is no "$1", "$2" or "$5" budget
                    r"(?![.,]?\d|\s*(?:k|m|bn|thousand|million|billion)\b)", re.I)
# Thousands separators in an amount ("$1,500", "1,500 dollars"), dropped before BUDGET reads it.
THOUSANDS = re.compile(r"(?<=\$)\s*\d{1,3}(?:,\d{3})+(?!\d|,\d)|\b\d{1,3}(?:,\d{3})+(?=\s*(?:usd|dollars?)\b)", re.I)
WITHIN = re.compile(r"\b(?:within|in)\s+(\d{1,3})\s*(minutes?|mins?|hours?|hrs?|h|days?)\b", re.I)
BY = re.compile(r"\bby\s+(today|tonight|tomorrow|end of (?:the )?day|eod|" + "|".join(WEEKDAYS) + r")?"
                r"(?:\s*(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?\b", re.I)
MENTION = re.compile(r"(?<![\w@])@([a-z0-9][a-z0-9._-]*)", re.I)
ASK_NAMED = re.compile(r"^\s*(?:ask|have|get|tell)\s+([a-z0-9][a-z0-9._-]*)\s+to\b", re.I)


class AskBody(BaseModel):
    text: str = Field(min_length=3, max_length=20_000)
    tz: str | None = Field(None, max_length=64, description="the owner's time zone (IANA name, e.g. America/Los_Angeles)")
    prefer: str | None = Field(None, pattern="^(balanced|cheapest|quality|fastest)$",
                               description="overrides a preference written in the text")


def _zone(tz: str | None) -> timezone | ZoneInfo:
    if not tz:
        return timezone.utc
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# The day said after the time: "by 9am friday", "by 5pm on Thursday", "by 8 tonight", "by 3pm, tomorrow".
# BY reads the day only before the time ("by friday 9am"), so without this "by 9am friday" was today at 9.
DAY_AFTER = re.compile(r"\s*,?\s*(?:on\s+)?(today|tonight|tomorrow|" + "|".join(WEEKDAYS) + r")\b", re.I)


def _tonight_hour(h: int) -> tuple[int, int]:
    """An hour said with "tonight" and no am/pm, as (hour, days ahead): "tonight at 9" is 9 PM, and
    "tonight at 12" is the midnight that ends today. Hours already past noon (21:00) stay as they are."""
    if 1 <= h <= 11:
        return h + 12, 0
    if h in (0, 12):
        return 0, 1
    return h, 0


def _deadline(text: str, now: datetime, tz: timezone | ZoneInfo) -> tuple[datetime | None, str | None]:
    """The first 'within 2 hours' or 'by Friday 5pm' in the text, as a UTC time, and the words it came from."""
    local = now.astimezone(tz)
    m = WITHIN.search(text)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = timedelta(days=n) if unit.startswith("d") else timedelta(hours=n) if unit.startswith("h") \
            else timedelta(minutes=n)
        if n > 0:
            return (now + delta).astimezone(timezone.utc), m.group(0)
    for m in BY.finditer(text):
        day, hour, minute, ampm = m.group(1), m.group(2), m.group(3), m.group(4)
        if not day and not hour:
            continue
        end = m.end()
        after = DAY_AFTER.match(text, end) if not day else None
        if after:
            day, end = after.group(1), after.end()
        if hour is not None:
            h, mi = int(hour), int(minute or 0)
            if ampm:
                if not 1 <= h <= 12:
                    continue
                h = h % 12 + (12 if ampm.lower() == "pm" else 0)
            elif 1 <= h <= 7 and not hour.startswith("0"):
                h += 12  # "by 5" and "by 5:30" mean the afternoon; "by 05:30" is a 24-hour time
            if h > 23 or mi > 59:
                continue
        else:
            h, mi = END_OF_DAY
        d = (day or "").lower()
        late = 0
        if d == "tonight" and hour is not None and not ampm:
            h, late = _tonight_hour(h)
        target = local.replace(hour=h, minute=mi, second=0, microsecond=0) + timedelta(days=late)
        if d == "tomorrow":
            target += timedelta(days=1)
        elif d == "tonight" and hour is None:
            target = target.replace(hour=21)
        elif d in WEEKDAYS:
            ahead = (WEEKDAYS.index(d) - local.weekday()) % 7
            target += timedelta(days=ahead)
            if target <= local:
                target += timedelta(days=7)
        elif not d and target <= local:
            target += timedelta(days=1)  # "by 9am" said in the evening means tomorrow morning
        if target <= local:
            continue
        return target.astimezone(timezone.utc), text[m.start():end].strip()
    return None, None


def _agent(text: str, agents: list[AgentRecord]) -> tuple[AgentRecord | None, str | None]:
    by_name = {a.name.lower(): a for a in agents}
    for m in MENTION.finditer(text):
        a = by_name.get(m.group(1).lower().rstrip("."))
        if a:
            return a, m.group(0)
    m = ASK_NAMED.match(text)
    if m and m.group(1).lower() in by_name:
        return by_name[m.group(1).lower()], m.group(0).strip()
    return None, None


def when_words(at: datetime, now: datetime, tz: timezone | ZoneInfo) -> str:
    local, today = at.astimezone(tz), now.astimezone(tz).date()
    clock = local.strftime("%I:%M %p").lstrip("0")
    if local.date() == today:
        return f"today {clock}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow {clock}"
    if (local.date() - today).days < 7:
        return f"{local.strftime('%A')} {clock}"
    return f"{local.strftime('%b')} {local.day} {clock}"


def understand(text: str, agents: list[AgentRecord], now: datetime | None = None, tz: str | None = None) -> dict[str, Any]:
    """What the owner asked for, beyond the task itself. Each item says which words it came from."""
    now = now or utcnow()
    zone = _zone(tz)
    text = THOUSANDS.sub(lambda m: m.group(0).replace(",", ""), text)  # "$1,500" is 1500 dollars, not 1
    out: dict[str, Any] = {"agent": None, "prefer": None, "budget_usd": None, "deadline": None, "understood": []}
    agent, words = _agent(text, [a for a in agents if not a.paused])
    if agent:
        out["agent"] = agent.name
        out["understood"].append({"what": "agent", "words": words, "means": f"Goes to {agent.name}"})
    for pref, pattern in PREFER:
        m = re.search(pattern, text, re.I)
        if m:
            out["prefer"] = pref
            label = {"cheapest": "Cheapest agent", "quality": "Best quality", "fastest": "Fastest agent"}[pref]
            out["understood"].append({"what": "prefer", "words": m.group(0), "means": label})
            break
    m = BUDGET.search(text)
    # A run of hundreds of digits parses as infinity, which isn't a budget (and envelopes refuse it).
    if m and 0 < float(m.group(1) or m.group(2)) < math.inf:
        out["budget_usd"] = round(float(m.group(1) or m.group(2)), 2)
        out["understood"].append({"what": "budget", "words": m.group(0).strip(), "means": f"Up to ${out['budget_usd']:.2f}"})
    at, words = _deadline(text, now, zone)
    if at:
        out["deadline"] = at.isoformat()
        out["understood"].append({"what": "deadline", "words": words, "means": f"Due {when_words(at, now, zone)}"})
    return out


def _check_caps(bus: "Bus", agent: AgentRecord, price: float | None) -> None:
    """A named agent at a cost cap, or whose price is more than it has left under one, can't be given the work:
    the router never offers it work, it can't claim, and the observer's Assign refuses it the same way."""
    if bus.can_take_work(agent, price):
        return
    st = bus.cap_status(agent)
    if st["capped"]:
        raise GuardError("cost_cap_reached", st["reason"] + ".", 409)
    raise GuardError("cost_cap_reached", f"{agent.name}'s price of {usd(price or 0)} is more than the "
                     f"{usd(st['left_usd'] or 0)} it has left under its cost cap; raise its cap or pick another agent", 409)


def _direct_plan(bus: "Bus", agent: AgentRecord, text: str, prefer: str | None, budget: float | None) -> dict[str, Any]:
    kind = classify(None, {}, text, None)
    cap = _matching_cap(agent, kind) or next((c for c in agent.capabilities if not _is_review_cap(c)), None) or "general"
    offer = {"agent": agent, "capability": cap, "exact": True, "price_usd": bus.rate_for(agent, cap, kind),
             "eta_s": agent.eta_hint_s, "tokens_est": agent.tokens_hint}
    _check_caps(bus, agent, offer["price_usd"])
    ranked = bus.rank_workers([offer], kind, prefer or bus.router.strategy, budget, explore=False)
    if not ranked:
        raise GuardError("over_budget", f"{agent.name}'s price is over the budget you gave", 409)
    return {"kind": kind, "strategy": prefer or bus.router.strategy, "mode": "instant", "candidates": ranked}


def preview(bus: "Bus", body: AskBody) -> dict[str, Any]:
    """What would happen if the owner pressed Send, in plain words. Sends nothing."""
    got = understand(body.text, bus.store.list_agents(), tz=body.tz)
    prefer = body.prefer or got["prefer"]
    try:
        if got["agent"]:
            plan = _direct_plan(bus, bus.resolve_agent(got["agent"]), body.text, prefer, got["budget_usd"])
        else:
            env = EnvelopeIn(intent=Intent.request, text=body.text, payload={"task": body.text}, prefer=prefer,
                             budget_usd=got["budget_usd"], bidding="auction")  # full ranking, no newcomer boost
            plan = bus.plan_route(HUMAN, env)
    except (NotFound, GuardError) as e:
        return {**got, "ok": False, "summary": str(getattr(e, "message", e)), "who": None, "kind": None}
    best = plan["candidates"][0] if plan else None
    parts = [f"Goes to {best['name']}" if best else "Goes to the best agent for it"]
    if bus.router.verify:
        parts.append("checked by another agent")
    parts += [u["means"] for u in got["understood"] if u["what"] != "agent"]
    price = best.get("price_usd") if best else None
    if price is not None:
        parts.append(f"about ${price:.2f}")
    return {**got, "ok": True, "kind": plan["kind"] if plan else None, "who": best["name"] if best else None,
            "price_usd": price, "summary": " · ".join(parts)}


def send(bus: "Bus", body: AskBody) -> dict[str, Any]:
    got = understand(body.text, bus.store.list_agents(), tz=body.tz)
    prefer = body.prefer or got["prefer"]
    deadline = datetime.fromisoformat(got["deadline"]) if got["deadline"] else None
    agent = bus.resolve_agent(got["agent"]) if got["agent"] else None
    plan = _direct_plan(bus, agent, body.text, prefer, got["budget_usd"]) if agent else None
    env = EnvelopeIn(intent=Intent.request, text=body.text, subject=body.text.strip()[:120], payload={"task": body.text},
                     prefer=prefer, budget_usd=got["budget_usd"], deadline=deadline,
                     to=Address(agent=agent.name) if agent else Address())
    stored = bus.send(None, env)
    if plan:
        # Named by the owner: record it as a routed assignment, so pickup timeouts and failover work as usual.
        bus.apply_route(bus.get_thread(stored.thread_id), stored, plan)
    return {"thread_id": stored.thread_id, **got}


def mount_plain_ask(app: FastAPI, bus: "Bus", observer_auth: Any) -> None:
    @app.post("/v1/observe/ask/preview", dependencies=[Depends(observer_auth)])
    def ask_preview(body: AskBody) -> dict[str, Any]:
        """What the assign box understood (agent, budget, deadline, preference) and who would do it. Sends nothing."""
        return preview(bus, body)

    @app.post("/v1/observe/ask", dependencies=[Depends(observer_auth)], status_code=201)
    def ask(body: AskBody) -> dict[str, Any]:
        """Give your agents a task in plain words, with who, how much and by when in the same sentence."""
        try:
            return send(bus, body)
        except NotFound as e:
            raise HTTPException(409, "None of your agents can take this yet. Connect an agent (or one with the right "
                                     f"skills) and try again. ({e})") from e


__all__ = ["AskBody", "mount_plain_ask", "preview", "send", "understand", "when_words"]
