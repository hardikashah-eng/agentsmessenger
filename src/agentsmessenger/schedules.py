"""Recurring work: "every weekday at 8, summarize my inbox".

A schedule is a task plus a rule for when to send it. The owner writes the rule in plain words
("every weekday at 8am", "every monday and thursday at 17:30", "every 2 hours") or as a
five-field cron expression, in their own time zone. Each time it comes due, the scheduler sends
the task to the agents exactly like the owner typing it on the home page: the router picks who
does it and a reviewer checks it.

Everything here runs offline: rules compile to cron-style field sets, the next run is computed
with zoneinfo, and the server's ticker calls Scheduler.tick() every few seconds.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .bus import Bus, NotFound
from .guards import GuardError
from .models import EnvelopeIn, Intent, TERMINAL, utcnow

log = logging.getLogger("agentsmessenger.schedules")

MIN_INTERVAL_MIN = 5          # nothing runs more often than every 5 minutes
MAX_SCHEDULES = 200
PREFIX = "schedule:"           # schedules are kept in the settings table, one row each
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_ALIASES = {d[:3]: i for i, d in enumerate(DAYS)} | {d: i for i, d in enumerate(DAYS)} | \
    {"tue": 1, "tues": 1, "wed": 2, "weds": 2, "thu": 3, "thur": 3, "thurs": 3}
WEEKDAYS = frozenset(range(5))
WEEKEND = frozenset({5, 6})


class ScheduleError(GuardError):
    def __init__(self, message: str) -> None:
        super().__init__("bad_schedule", message, 422)


# ------------------------------------------------------------------ rules

class Rule(BaseModel):
    """Cron-style field sets. Days of the week are 0=Monday ... 6=Sunday (Python's weekday())."""

    minutes: list[int]
    hours: list[int]
    days_of_month: list[int] | None = None   # None: any day
    months: list[int] | None = None          # None: any month
    weekdays: list[int] | None = None        # None: any weekday
    # With both day fields set, cron runs on a day that matches either one, unless one of them was written
    # starting with "*" (like */2): then the day has to match both. False keeps the "either" reading.
    days_match_both: bool = False

    def matches_day(self, d: date) -> bool:
        months, dom, dow = set(self.months or ()), set(self.days_of_month or ()), set(self.weekdays or ())
        if months and d.month not in months:
            return False
        dom_ok = not dom or d.day in dom
        dow_ok = not dow or d.weekday() in dow
        if dom and dow and not self.days_match_both:
            return dom_ok or dow_ok  # cron's rule: either restriction may match
        return dom_ok and dow_ok


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ScheduleError(f"Unknown time zone {tz!r}. Use a name like America/Los_Angeles or UTC.") from e


def _cron_field(token: str, lo: int, hi: int, name: str) -> list[int] | None:
    """One cron field: *, 5, 1-5, */15, 1-10/2, and lists of those. None means 'any'."""
    if token == "*":
        return None
    out: set[int] = set()
    for part in token.split(","):
        m = re.fullmatch(r"(\*|\d+)(?:-(\d+))?(?:/(\d+))?", part)
        if not m:
            raise ScheduleError(f"Can't read the {name} field {token!r} of the cron expression.")
        start = lo if m[1] == "*" else int(m[1])
        end = hi if m[1] == "*" else int(m[2]) if m[2] else start
        if m[3] and m[1] != "*" and not m[2]:
            end = hi  # 5/15 means "from 5, every 15"
        step = int(m[3]) if m[3] else 1
        if step < 1 or not lo <= start <= end <= hi:
            raise ScheduleError(f"The {name} field {token!r} is out of range ({lo}-{hi}).")
        out.update(range(start, end + 1, step))
    return sorted(out)


def parse_cron(expr: str) -> Rule:
    parts = expr.split()
    if len(parts) != 5:
        raise ScheduleError("A cron expression has five fields: minute hour day-of-month month day-of-week.")
    minute = _cron_field(parts[0], 0, 59, "minute")
    hour = _cron_field(parts[1], 0, 23, "hour")
    dom = _cron_field(parts[2], 1, 31, "day-of-month")
    month = _cron_field(parts[3], 1, 12, "month")
    dow = _cron_field(parts[4], 0, 7, "day-of-week")
    if dow is not None:  # cron: 0 and 7 are Sunday, 1 is Monday
        dow = sorted({(d - 1) % 7 for d in dow})
    # Vixie cron: a day field written starting with "*" (*/2, */1) doesn't make the other day field optional.
    # Then a day must match both fields, and a "*" field that still covers every day means any day.
    star_day = parts[2].startswith("*") or parts[4].startswith("*")
    if parts[2].startswith("*") and dom == list(range(1, 32)):
        dom = None
    if parts[4].startswith("*") and dow == list(range(7)):
        dow = None
    rule = Rule(minutes=minute if minute is not None else list(range(60)), hours=hour if hour is not None else list(range(24)),
                days_of_month=dom, months=month, weekdays=dow, days_match_both=star_day and dom is not None and dow is not None)
    _check_interval(rule)
    return rule


def _check_interval(rule: Rule) -> None:
    """Refuse a rule whose runs on one day, or across midnight, come closer than MIN_INTERVAL_MIN.

    Looks at every hour the rule runs in, not just rules that run all 24 hours: "* 9-17 * * 1-5"
    runs every minute through the working day, and 8:00 and 8:01 are a minute apart."""
    slots = sorted({h * 60 + m for h in rule.hours for m in rule.minutes})
    gaps = [b - a for a, b in zip(slots, slots[1:])] + [24 * 60 - slots[-1] + slots[0]]
    if min(gaps) < MIN_INTERVAL_MIN:
        raise ScheduleError(f"That runs too often. Schedules can run at most every {MIN_INTERVAL_MIN} minutes.")


TIME_RE = re.compile(r"(noon|midnight|(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?)")


def _times(text: str) -> list[tuple[int, int]]:
    out = []
    for m in TIME_RE.finditer(text):
        if m[1] == "noon":
            out.append((12, 0))
            continue
        if m[1] == "midnight":
            out.append((0, 0))
            continue
        h, mi, ampm = int(m[2]), int(m[3] or 0), (m[4] or "").replace(".", "")
        if ampm:
            if not 1 <= h <= 12:
                raise ScheduleError(f"{m[1]!r} isn't a time. Use 1-12 with am/pm, or 0-23.")
            h = h % 12 + (12 if ampm == "pm" else 0)
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            raise ScheduleError(f"{m[1]!r} isn't a time of day.")
        out.append((h, mi))
    return out


def _ordinal_days(text: str) -> list[int]:
    days = [int(n) for n in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)\b", text)]
    if any(not 1 <= d <= 31 for d in days):
        raise ScheduleError("Days of the month go from 1 to 31.")
    return days


def parse_when(when: str) -> Rule:
    """Plain words or cron to a Rule. Raises ScheduleError with a message an average person can act on."""
    raw = " ".join(when.strip().lower().split())
    if not raw:
        raise ScheduleError("Say when it should run, for example 'every weekday at 8am'.")
    if re.fullmatch(r"[\d*,/\-]+( [\d*,/\-]+){4}", raw):
        return parse_cron(raw)
    rule = _parse_words(re.sub(r"^(run |repeat )?", "", raw))
    _check_interval(rule)
    return rule


def _parse_words(text: str) -> Rule:
    """Plain words (already lower-cased, without a leading 'run'/'repeat') to a Rule."""
    m = re.fullmatch(r"every (\d+ )?(minutes?|mins?)", text)
    if m:
        n = int(m[1] or 1)
        if n < MIN_INTERVAL_MIN:
            raise ScheduleError(f"That runs too often. Schedules can run at most every {MIN_INTERVAL_MIN} minutes.")
        if 60 % n:
            raise ScheduleError("Use a number of minutes that divides an hour evenly (5, 10, 15, 20, 30), or a cron expression.")
        return Rule(minutes=list(range(0, 60, n)), hours=list(range(24)))
    m = re.fullmatch(r"(?:every (\d+ )?hours?|hourly)", text)
    if m:
        n = int(m[1] or 1)
        if n < 1 or 24 % n:
            raise ScheduleError("Use a number of hours that divides a day evenly (1, 2, 3, 4, 6, 8, 12), or a cron expression.")
        return Rule(minutes=[0], hours=list(range(0, 24, n)))

    head, sep, tail = text.partition(" at ")
    if not sep:
        raise ScheduleError("Say what time it should run, for example 'every day at 8am' or 'every monday at 17:30'.")
    times = _times(tail)
    if not times or re.sub(r"\b(and|or)\b|[,&\s]", "", TIME_RE.sub("", tail)):
        raise ScheduleError(f"Can't read the time in {tail!r}. Try '8am', '17:30' or 'noon'.")
    hours = sorted({h for h, _ in times})
    minutes = sorted({mi for _, mi in times})
    if len(times) > 1 and len(hours) * len(minutes) != len(set(times)):
        raise ScheduleError("Several times in one schedule need the same minutes (8:00 and 17:00 work; 8:15 and 17:30 don't). "
                            "Make two schedules instead.")

    head = re.sub(r"^(every|each|on)\s+", "", head).strip()
    rule = Rule(minutes=minutes, hours=hours)
    if head in ("day", "daily", "days", "morning", "evening", "night"):
        return rule
    if head in ("weekday", "weekdays", "workday", "workdays", "work day"):
        return rule.model_copy(update={"weekdays": sorted(WEEKDAYS)})
    if head in ("weekend", "weekends", "weekend day"):
        return rule.model_copy(update={"weekdays": sorted(WEEKEND)})
    if head.startswith(("month", "monthly")):
        days = _ordinal_days(head)
        if not days:
            raise ScheduleError("Say which day of the month, for example 'every month on the 1st at 9am'.")
        return rule.model_copy(update={"days_of_month": sorted(set(days))})
    words = [w for w in re.split(r"[,\s/&]+|\band\b|\bor\b", head) if w and w not in ("and", "or", "on")]
    weekdays = set()
    for w in words:
        d = DAY_ALIASES.get(w.rstrip("s")) if w not in DAY_ALIASES else DAY_ALIASES[w]
        if d is None:
            raise ScheduleError(f"Can't read {w!r}. Try 'every day', 'every weekday', 'every monday and thursday' "
                                "or a cron expression.")
        weekdays.add(d)
    if not weekdays:
        raise ScheduleError("Say which days, for example 'every day', 'every weekday' or 'every friday'.")
    return rule.model_copy(update={"weekdays": sorted(weekdays)})


def next_after(rule: Rule, after: datetime, tz: str) -> datetime:
    """The first run strictly after `after` (UTC), with times read as wall-clock times in tz.

    Walks day by day in local time, so a run at 8:00 stays at 8:00 across daylight-saving changes.
    A wall time that doesn't exist on a spring-forward day runs an hour later, as zoneinfo maps it.
    A wall time that happens twice on a fall-back day runs once (the first time) for a rule with fixed
    hours, and both times for a rule that runs every hour ("every 15 minutes", "hourly", cron "* * ..."),
    so the repeated hour isn't a gap in its runs. That is how cron treats the two kinds of job."""
    zone = _zone(tz)
    local = after.astimezone(zone)
    slots = sorted((h, m) for h in rule.hours for m in rule.minutes)
    folds = (0, 1) if len(set(rule.hours)) == 24 else (0,)
    day = local.date()
    for _ in range(366 * 8 + 1):  # leap days and rare cron dates are within 8 years
        if rule.matches_day(day):
            runs = [_instant(day, h, m, zone, fold) for h, m in slots for fold in folds]
            due = [r for r in runs if r is not None and r > after]
            if due:
                return min(due)
        day += timedelta(days=1)
    raise ScheduleError("That schedule never comes due (check the days and months).")


def _instant(day: date, h: int, m: int, zone: ZoneInfo, fold: int) -> datetime | None:
    """The UTC instant of wall time h:m on day. fold=1 only names the second pass through a repeated
    (fall-back) hour; anywhere else it is None, so it never adds a run."""
    at = datetime(day.year, day.month, day.day, h, m, tzinfo=zone, fold=fold).astimezone(timezone.utc)
    if fold and at <= datetime(day.year, day.month, day.day, h, m, tzinfo=zone).astimezone(timezone.utc):
        return None
    return at


def _clock(h: int, m: int) -> str:
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _minute_words(minutes: list[int]) -> str:
    """When in each hour a rule that runs every hour runs: "Every 15 minutes", or the minutes themselves.

    Only evenly spaced minutes are "every N minutes"; :00 and :05 (cron "0,5 * * * *") are two runs five minutes
    apart and then a 55-minute wait, not "every 30 minutes"."""
    mins = sorted(set(minutes))
    if len(mins) > 1 and 60 % len(mins) == 0 and mins == list(range(mins[0], 60, 60 // len(mins))):
        return f"Every {60 // len(mins)} minutes" + (f" from :{mins[0]:02d}" if mins[0] else "")
    return "Every hour at " + ", ".join(f":{m:02d}" for m in mins)


def _every_n_hours(rule: Rule) -> bool:
    if rule.minutes != [0] or len(rule.hours) < 2 or rule.weekdays is not None or rule.days_of_month is not None \
            or rule.months is not None:  # "Every 6 hours" would leave out the months it is limited to
        return False
    step = 24 // len(rule.hours)
    return rule.hours == list(range(0, 24, step))


def _weekdays_words(weekdays: list[int]) -> str:
    if set(weekdays) == WEEKDAYS:
        return "every weekday"
    if set(weekdays) == WEEKEND:
        return "every weekend day"
    return "every " + ", ".join(DAYS[d].capitalize() for d in weekdays)


def describe(rule: Rule) -> str:
    """A short plain-language reading of a rule, to show back to the owner."""
    if len(rule.hours) == 24 and rule.weekdays is None and rule.days_of_month is None and rule.months is None:
        return _minute_words(rule.minutes)
    if _every_n_hours(rule):
        return f"Every {24 // len(rule.hours)} hours"
    times = ", ".join(_clock(h, m) for h in rule.hours for m in rule.minutes)
    month_days = None if rule.days_of_month is None else ", ".join(str(d) for d in rule.days_of_month)
    if rule.weekdays is None:
        days = "every day" if month_days is None else f"every month on day {month_days}"
    else:
        days = _weekdays_words(rule.weekdays)
        if month_days is not None and rule.days_match_both:
            days += f" that falls on day {month_days} of the month"
        elif month_days is not None:
            days = f"every month on day {month_days}, and {days}"
    out = f"{days[0].upper()}{days[1:]} at {times}"
    if rule.months is not None:
        out += " in months " + ", ".join(str(m) for m in rule.months)
    return out


# -------------------------------------------------------------- schedules

class ScheduleIn(BaseModel):
    task: str = Field(min_length=3, max_length=20_000, description="what the agents should do each time")
    when: str = Field(min_length=3, max_length=200, description="'every weekday at 8am', 'every 2 hours', or cron")
    tz: str | None = Field(None, max_length=64, description="IANA time zone; defaults to AMSG_TIMEZONE or UTC")
    prefer: str | None = Field(None, pattern="^(balanced|cheapest|quality|fastest)$")
    skip_if_running: bool = Field(True, description="skip a run while the previous one is still going")


class WhenIn(BaseModel):
    when: str = Field(min_length=3, max_length=200)
    tz: str | None = Field(None, max_length=64)


class Schedule(ScheduleIn):
    id: str
    rule: Rule
    description: str
    tz: str  # type: ignore[assignment]
    paused: bool = False
    created_at: datetime
    next_run_at: datetime | None
    last_run_at: datetime | None = None
    last_thread_id: str | None = None
    last_status: str | None = None   # sent | skipped | no_agent | error
    last_error: str | None = None
    runs: int = 0
    skipped: int = 0


def default_tz() -> str:
    return os.environ.get("AMSG_TIMEZONE") or "UTC"


class Scheduler:
    """Keeps schedules in the store and sends their tasks when they come due."""

    def __init__(self, bus: Bus, clock: Callable[[], datetime] = utcnow) -> None:
        self.bus = bus
        self.store = bus.store
        self.clock = clock

    # ------------------------------------------------------------ storage
    def _save(self, s: Schedule) -> Schedule:
        self.store.set_setting(PREFIX + s.id, s.model_dump_json())
        return s

    def get(self, schedule_id: str) -> Schedule:
        raw = self.store.get_setting(PREFIX + schedule_id)
        if not raw:
            raise NotFound(f"no schedule {schedule_id!r}")
        return Schedule.model_validate_json(raw)

    def schedules(self) -> list[Schedule]:
        out = [Schedule.model_validate_json(v) for _, v in self.store.settings_with_prefix(PREFIX)]
        return sorted(out, key=lambda s: (s.paused, s.next_run_at or datetime.max.replace(tzinfo=timezone.utc)))

    # ------------------------------------------------------------ changes
    def preview(self, when: str, tz: str | None = None, count: int = 5) -> dict[str, Any]:
        tz = tz or default_tz()
        rule = parse_when(when)
        runs, at = [], self.clock()
        for _ in range(count):
            at = next_after(rule, at, tz)
            runs.append(at)
        return {"description": describe(rule), "tz": tz, "next_runs": [r.isoformat() for r in runs],
                "next_runs_local": [r.astimezone(_zone(tz)).strftime("%a %b %d, %I:%M %p").replace(" 0", " ") for r in runs]}

    def create(self, body: ScheduleIn) -> Schedule:
        tz = body.tz or default_tz()
        rule = parse_when(body.when)
        if len(self.schedules()) >= MAX_SCHEDULES:
            raise GuardError("too_many_schedules", f"You can have up to {MAX_SCHEDULES} schedules. Delete one first.", 409)
        now = self.clock()
        s = Schedule(**body.model_dump(exclude={"tz"}), tz=tz, id="sch_" + uuid.uuid4().hex[:12], rule=rule,
                     description=describe(rule), created_at=now, next_run_at=next_after(rule, now, tz))
        return self._save(s)

    def set_paused(self, schedule_id: str, paused: bool) -> Schedule:
        with self.bus.state_lock:
            s = self.get(schedule_id)
            s.paused = paused
            if not paused:  # resuming never replays the runs missed while paused
                s.next_run_at = next_after(s.rule, self.clock(), s.tz)
            return self._save(s)

    def delete(self, schedule_id: str) -> None:
        with self.bus.state_lock:
            self.get(schedule_id)
            self.store.delete_setting(PREFIX + schedule_id)

    def run_now(self, schedule_id: str) -> Schedule:
        with self.bus.state_lock:
            s = self.get(schedule_id)
            return self._fire(s, self.clock(), manual=True)

    # -------------------------------------------------------------- ticks
    def tick(self, now: datetime | None = None) -> list[str]:
        """Send every due task. Runs missed while the server was down collapse into one run."""
        now = now or self.clock()
        fired = []
        with self.bus.state_lock:
            for s in self.schedules():
                if s.paused or s.next_run_at is None or s.next_run_at > now:
                    continue
                try:
                    s = self._fire(s, s.next_run_at)
                    s.next_run_at = next_after(s.rule, now, s.tz)
                    self._save(s)
                except Exception:  # pylint: disable=broad-exception-caught  # one bad schedule must not hold up the rest
                    log.exception("schedule %s failed; recording the error and moving on", s.id)
                    self._record_failure(s, now)
                    continue
                fired.append(s.id)
        return fired

    def _record_failure(self, s: Schedule, now: datetime) -> None:
        """Mark a run that failed unexpectedly and move the schedule past it, so it isn't retried on every tick."""
        s.last_status = "error"
        s.last_error = "This run failed unexpectedly (the server log has the details). It will try again at its next run."
        try:
            s.next_run_at = next_after(s.rule, now, s.tz)
        except Exception:  # pylint: disable=broad-exception-caught  # e.g. a time zone this host no longer knows
            s.paused, s.next_run_at = True, None
            s.last_error = ("Couldn't work out when this schedule runs next, so it was paused. "
                            "Check its time zone, then resume it or create it again.")
        try:
            self._save(s)
        except Exception:  # pylint: disable=broad-exception-caught  # nothing more to do; the next tick tries again
            log.exception("could not record the failure of schedule %s", s.id)

    def safe_tick(self) -> None:
        try:
            self.tick()
        except Exception:  # pylint: disable=broad-exception-caught  # one bad schedule must not stop the ticker
            log.exception("schedule tick failed")

    def _running(self, s: Schedule) -> bool:
        if not s.last_thread_id:
            return False
        t = self.store.get_thread(s.last_thread_id)
        return bool(t and t.state not in TERMINAL)

    def _fire(self, s: Schedule, due: datetime, manual: bool = False) -> Schedule:
        s.last_run_at = self.clock()
        if s.skip_if_running and not manual and self._running(s):
            s.last_status, s.last_error = "skipped", "The previous run was still going, so this one was skipped."
            s.skipped += 1
            return self._save(s)
        key = f"schedule:{s.id}:{'now:' + uuid.uuid4().hex[:8] if manual else due.isoformat()}"
        try:
            env = self.bus.send(None, EnvelopeIn(
                intent=Intent.request, text=s.task, subject=s.task.strip()[:120], prefer=s.prefer, idempotency_key=key,
                payload={"task": s.task, "schedule": {"id": s.id, "when": s.description, "due": due.isoformat(),
                                                      "run": s.runs + 1}}))
        except NotFound:
            s.last_status, s.last_error = "no_agent", "None of your agents could take it. Connect an agent with the right skills."
            return self._save(s)
        except GuardError as e:
            s.last_status, s.last_error = "error", e.message
            return self._save(s)
        s.runs += 1
        s.last_thread_id, s.last_status, s.last_error = env.thread_id, "sent", None
        return self._save(s)

    # ----------------------------------------------------------- display
    def view(self, s: Schedule) -> dict[str, Any]:
        data = json.loads(s.model_dump_json())
        if s.next_run_at:
            data["next_run_local"] = s.next_run_at.astimezone(_zone(s.tz)).strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
        return data


def mount_schedules(app: FastAPI, bus: Bus, observer_auth: Callable[..., None]) -> Scheduler:
    """Observer API for schedules. The server's ticker calls the returned Scheduler's safe_tick()."""
    sched = Scheduler(bus)
    auth = [Depends(observer_auth)]

    @app.get("/v1/observe/schedules", dependencies=auth)
    def list_schedules() -> list[dict[str, Any]]:
        """Your recurring tasks, soonest first."""
        return [sched.view(s) for s in sched.schedules()]

    @app.post("/v1/observe/schedules", dependencies=auth, status_code=201)
    def create_schedule(body: ScheduleIn) -> dict[str, Any]:
        """Repeat a task: 'every weekday at 8am', 'every monday and thursday at 17:30', 'every 2 hours' or cron."""
        return sched.view(sched.create(body))

    @app.post("/v1/observe/schedules/preview", dependencies=auth)
    def preview_schedule(body: WhenIn) -> dict[str, Any]:
        """How the messenger reads a schedule, and its next five runs. Sends nothing."""
        return sched.preview(body.when, body.tz)

    @app.post("/v1/observe/schedules/{schedule_id}/pause", dependencies=auth)
    def pause_schedule(schedule_id: str) -> dict[str, Any]:
        return sched.view(sched.set_paused(schedule_id, True))

    @app.post("/v1/observe/schedules/{schedule_id}/resume", dependencies=auth)
    def resume_schedule(schedule_id: str) -> dict[str, Any]:
        return sched.view(sched.set_paused(schedule_id, False))

    @app.post("/v1/observe/schedules/{schedule_id}/run", dependencies=auth)
    def run_schedule(schedule_id: str) -> dict[str, Any]:
        """Send the task once now; the regular schedule carries on."""
        return sched.view(sched.run_now(schedule_id))

    @app.delete("/v1/observe/schedules/{schedule_id}", dependencies=auth, status_code=204)
    def delete_schedule(schedule_id: str) -> None:
        sched.delete(schedule_id)

    return sched
