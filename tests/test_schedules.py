"""Recurring work: plain-language schedules, time zones, missed runs, overlap and the observer API."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.models import ThreadState
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import (
    Rule, ScheduleError, ScheduleIn, Scheduler, describe, next_after, parse_cron, parse_when,
)
from agentsmessenger.server import create_app

OBS = "obs_test"
UTC = timezone.utc


def at(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def setup():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    Client(http=http, token=OBS).register("writer", ["text.write", "summarize"])
    clock = Clock(at(2026, 12, 14, 15, 0))  # a Monday, 7:00 in Los Angeles
    return bus, http, Scheduler(bus, clock=clock), clock


# ------------------------------------------------------------- parsing

@pytest.mark.parametrize("when,weekdays,hours,minutes", [
    ("every weekday at 8", [0, 1, 2, 3, 4], [8], [0]),
    ("Every weekday at 8am", [0, 1, 2, 3, 4], [8], [0]),
    ("every day at 7:30 pm", None, [19], [30]),
    ("daily at noon", None, [12], [0]),
    ("every monday and thursday at 17:30", [0, 3], [17], [30]),
    ("every Mon, Wed & Fri at 9am", [0, 2, 4], [9], [0]),
    ("on sundays at midnight", [6], [0], [0]),
    ("every weekend at 10", [5, 6], [10], [0]),
    ("every day at 8am and 5pm", None, [8, 17], [0]),
    ("every tues and thurs at 6:15am", [1, 3], [6], [15]),
])
def test_plain_language(when, weekdays, hours, minutes):
    r = parse_when(when)
    assert (r.weekdays, r.hours, r.minutes) == (weekdays, hours, minutes)


def test_intervals_and_months():
    assert parse_when("every 15 minutes").minutes == [0, 15, 30, 45]
    assert parse_when("every 2 hours").hours == list(range(0, 24, 2))
    assert parse_when("hourly").minutes == [0] and len(parse_when("hourly").hours) == 24
    r = parse_when("every month on the 1st and 15th at 9am")
    assert r.days_of_month == [1, 15] and r.hours == [9]


@pytest.mark.parametrize("when,needle", [
    ("every minute", "too often"),
    ("every 3 minutes", "too often"),
    ("every 7 minutes", "divides an hour"),
    ("every 5 hours", "divides a day"),
    ("every weekday", "what time"),
    ("every funday at 8", "Can't read 'funday'"),
    ("every day at 25:00", "isn't a time"),
    ("every day at 13pm", "isn't a time"),
    ("every day at 8:15 and 17:30", "same minutes"),
    ("every day at eight", "Can't read the time"),
    ("every month at 9", "which day of the month"),
    ("* * * *", "what time"),
    ("*/2 * * * *", "too often"),
    ("0 25 * * *", "out of range"),
    ("0 8 31 2 *", "never comes due"),
])
def test_bad_schedules_explain_themselves(when, needle):
    with pytest.raises(ScheduleError) as e:
        next_after(parse_when(when), at(2026, 1, 1), "UTC")
    assert needle in e.value.message and e.value.status == 422


def test_cron():
    r = parse_cron("30 8 * * 1-5")
    assert (r.minutes, r.hours, r.weekdays) == ([30], [8], [0, 1, 2, 3, 4])
    assert parse_cron("0 9 * * 0").weekdays == [6] and parse_cron("0 9 * * 7").weekdays == [6]  # Sunday both ways
    assert parse_cron("*/20 * * * *").minutes == [0, 20, 40]
    assert parse_cron("0 0 1 */3 *").months == [1, 4, 7, 10]
    assert parse_when("0 12 * * *").hours == [12]  # cron passes through parse_when
    # dom and dow both restricted: either matches (cron rule)
    r = parse_cron("0 9 1 * 1")
    assert next_after(r, at(2026, 12, 14, 10), "UTC") == at(2026, 12, 21, 9)  # next Monday before the 1st
    assert next_after(r, at(2026, 12, 28, 10), "UTC") == at(2027, 1, 1, 9)    # the 1st before next Monday


def test_describe():
    assert describe(parse_when("every weekday at 8")) == "Every weekday at 8:00 AM"
    assert describe(parse_when("every monday and thursday at 17:30")) == "Every Monday, Thursday at 5:30 PM"
    assert describe(parse_when("every 15 minutes")) == "Every 15 minutes"
    assert describe(parse_when("every 6 hours")) == "Every 6 hours"
    assert describe(parse_when("hourly")) == "Every hour at :00"
    assert describe(parse_when("every month on the 1st at 9am")) == "Every month on day 1 at 9:00 AM"
    assert describe(Rule(minutes=[0], hours=[0], months=[1])) == "Every day at 12:00 AM in months 1"


# ------------------------------------------------------------ next run

def test_time_zone_and_daylight_saving():
    weekday8 = parse_when("every weekday at 8")
    la = "America/Los_Angeles"
    # Friday 8:00 PST is 16:00 UTC; after it, the next run is Monday.
    assert next_after(weekday8, at(2027, 3, 12, 15, 59), la) == at(2027, 3, 12, 16, 0)
    assert next_after(weekday8, at(2027, 3, 12, 16, 0), la) == at(2027, 3, 15, 15, 0)  # Monday, now PDT (clocks moved Mar 14)
    assert next_after(parse_when("every day at 8"), at(2027, 11, 6, 16), la) == at(2027, 11, 7, 16)  # back to PST
    # 2:30 doesn't exist on the spring-forward day; it runs once, an hour later in wall time.
    gap = next_after(parse_when("every day at 2:30am"), at(2027, 3, 14, 0), la)
    assert gap == at(2027, 3, 14, 10, 30)
    with pytest.raises(ScheduleError, match="Unknown time zone"):
        next_after(weekday8, at(2027, 1, 1), "Mars/Olympus")


# --------------------------------------------------------- scheduler

def test_due_task_goes_to_the_router(setup):
    bus, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Summarize my inbox and list anything urgent", when="every weekday at 8am",
                                tz="America/Los_Angeles"))
    assert s.next_run_at == at(2026, 12, 14, 16)  # today at 8:00 PST
    assert sched.tick() == []
    clock.now = at(2026, 12, 14, 16, 0, 5)
    assert sched.tick() == [s.id]
    s = sched.get(s.id)
    assert s.runs == 1 and s.last_status == "sent" and s.next_run_at == at(2026, 12, 15, 16)
    t = bus.get_thread(s.last_thread_id)
    assert t.assigned_to and t.subject.startswith("Summarize my inbox")
    req = bus.store.thread_messages(t.id)[0]
    assert req.payload["schedule"]["id"] == s.id and req.payload["schedule"]["run"] == 1
    assert sched.tick() == []  # nothing more due


def test_missed_runs_collapse_into_one(setup):
    _, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Summarize the build status", when="every hour", tz="UTC"))
    clock.now = at(2026, 12, 14, 21, 30)  # server was down for six runs
    assert sched.tick() == [s.id]
    s = sched.get(s.id)
    assert s.runs == 1 and s.next_run_at == at(2026, 12, 14, 22)


def test_overlap_is_skipped_until_the_previous_run_ends(setup):
    bus, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Draft my daily standup notes", when="every 30 minutes", tz="UTC"))
    clock.now = at(2026, 12, 14, 15, 30)
    sched.tick()
    first = sched.get(s.id).last_thread_id
    clock.now = at(2026, 12, 14, 16, 0)
    sched.tick()
    s = sched.get(s.id)
    assert s.last_status == "skipped" and s.skipped == 1 and s.last_thread_id == first and s.runs == 1
    bus.set_state(None, first, ThreadState.done)
    clock.now = at(2026, 12, 14, 16, 30)
    sched.tick()
    s = sched.get(s.id)
    assert s.last_status == "sent" and s.runs == 2 and s.last_thread_id != first


def test_overlap_allowed_when_asked(setup):
    _, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Summarize the status page", when="every 30 minutes", tz="UTC", skip_if_running=False))
    for minutes in (30, 60, 90):
        clock.now = at(2026, 12, 14, 15) + timedelta(minutes=minutes)
        sched.tick()
    assert sched.get(s.id).runs == 3


def test_no_agent_is_reported_and_the_schedule_keeps_going(setup):
    _, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Fix the flaky unit tests in parse_date()", when="every day at 9", tz="UTC"))
    clock.now = at(2026, 12, 15, 9)
    sched.tick()
    s = sched.get(s.id)
    assert s.last_status == "no_agent" and "Connect an agent" in s.last_error and s.runs == 0
    assert s.next_run_at == at(2026, 12, 16, 9)


def test_pause_resume_run_now_delete(setup):
    _, _, sched, clock = setup
    s = sched.create(ScheduleIn(task="Summarize the news on agent protocols", when="every day at 9", tz="UTC"))
    sched.set_paused(s.id, True)
    clock.now = at(2026, 12, 20, 12)
    assert sched.tick() == []
    s = sched.set_paused(s.id, False)  # resuming doesn't replay the missed week
    assert s.next_run_at == at(2026, 12, 21, 9) and s.runs == 0
    s = sched.run_now(s.id)
    assert s.runs == 1 and s.next_run_at == at(2026, 12, 21, 9)
    s = sched.run_now(s.id)  # a manual run isn't blocked by the one still going
    assert s.runs == 2
    sched.delete(s.id)
    assert sched.schedules() == []


def test_restart_does_not_send_twice(tmp_path):
    db = str(tmp_path / "m.db")
    bus = Bus(Store(db), router=RouterConfig(verify=False))
    Client(http=TestClient(create_app(bus, observer_token=OBS, tick_seconds=0)), token=OBS).register("w", ["summarize"])
    clock = Clock(at(2026, 12, 14, 7))
    sched = Scheduler(bus, clock=clock)
    s = sched.create(ScheduleIn(task="Summarize my inbox", when="every day at 8", tz="UTC"))
    clock.now = at(2026, 12, 14, 8)
    sched._fire(sched.get(s.id), s.next_run_at)  # pylint: disable=protected-access  # crash before next_run_at was saved
    again = Scheduler(Bus(Store(db), router=RouterConfig(verify=False)), clock=clock)
    again.tick()
    threads = [t for t in again.store.list_threads() if t.subject == "Summarize my inbox"]
    assert len(threads) == 1  # the same due time reuses its idempotency key


# ---------------------------------------------------------------- API

def test_observer_api(setup):
    _, http, _, _ = setup
    h = {"Authorization": f"Bearer {OBS}"}
    assert http.get("/v1/observe/schedules").status_code == 401
    p = http.post("/v1/observe/schedules/preview", json={"when": "every weekday at 8am", "tz": "Europe/Berlin"}, headers=h).json()
    assert p["description"] == "Every weekday at 8:00 AM" and p["tz"] == "Europe/Berlin" and len(p["next_runs"]) == 5
    bad = http.post("/v1/observe/schedules", json={"task": "Summarize my inbox", "when": "every funday at 8"}, headers=h)
    assert bad.status_code == 422 and bad.json()["error"] == "bad_schedule" and "funday" in bad.json()["message"]
    r = http.post("/v1/observe/schedules", json={"task": "Summarize my inbox", "when": "every day at 8"}, headers=h)
    assert r.status_code == 201
    sid = r.json()["id"]
    assert r.json()["tz"] == "UTC" and r.json()["next_run_local"]
    assert http.post(f"/v1/observe/schedules/{sid}/pause", headers=h).json()["paused"] is True
    assert http.post(f"/v1/observe/schedules/{sid}/resume", headers=h).json()["paused"] is False
    ran = http.post(f"/v1/observe/schedules/{sid}/run", headers=h).json()
    assert ran["runs"] == 1 and ran["last_thread_id"]
    assert [s["id"] for s in http.get("/v1/observe/schedules", headers=h).json()] == [sid]
    assert http.delete(f"/v1/observe/schedules/{sid}", headers=h).status_code == 204
    assert http.delete(f"/v1/observe/schedules/{sid}", headers=h).status_code == 404
    assert http.post("/v1/observe/schedules/nope/run", headers=h).status_code == 404


def test_default_time_zone_from_environment(setup, monkeypatch):
    _, http, _, _ = setup
    monkeypatch.setenv("AMSG_TIMEZONE", "Asia/Kolkata")
    r = http.post("/v1/observe/schedules", json={"task": "Plan my day", "when": "every day at 9"},
                  headers={"Authorization": f"Bearer {OBS}"})
    assert r.json()["tz"] == "Asia/Kolkata" and "T03:30:00" in r.json()["next_run_at"]  # 9:00 IST


def test_settings_prefix_is_literal():
    store = Store()
    store.set_setting("schedule:a", "1")
    store.set_setting("schedule_b", "2")  # '_' would match in a LIKE pattern
    store.set_setting("other", "3")
    assert store.settings_with_prefix("schedule:") == [("schedule:a", "1")]
    store.delete_setting("schedule:a")
    assert store.settings_with_prefix("schedule:") == []
