"""The five-minute floor holds for every schedule, not only ones that run all 24 hours."""

from datetime import datetime, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import ScheduleError, ScheduleIn, Scheduler, parse_when

MONDAY_9AM = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def _scheduler() -> Scheduler:
    return Scheduler(Bus(Store(), router=RouterConfig(verify=False)), clock=lambda: MONDAY_9AM)


@pytest.mark.parametrize("when", [
    "* 9-17 * * 1-5",              # every minute through the working day
    "*/1 0-22 * * *",              # every minute for 23 hours
    "*/2 8 * * *",                 # every 2 minutes for one hour
    "0,1 8 * * *",                 # 8:00 and 8:01
    "every day at 8:00 and 8:01",  # the same, in plain words
    "every weekday at 9:00 and 9:03",
])
def test_too_frequent_schedules_are_refused_and_not_stored(when):
    sched = _scheduler()
    with pytest.raises(ScheduleError, match="too often"):
        sched.create(ScheduleIn(task="Summarize the build status", when=when, tz="UTC"))
    assert not sched.schedules()
    assert not sched.tick(MONDAY_9AM.replace(minute=30))


@pytest.mark.parametrize("when", [
    "*/5 9-17 * * 1-5",
    "0 8,17 * * *",
    "every 5 minutes",
    "every day at 8am and 5pm",
    "every weekday at 9:00 and 9:05",
])
def test_schedules_at_the_floor_or_wider_are_kept(when):
    sched = _scheduler()
    s = sched.create(ScheduleIn(task="Summarize the build status", when=when, tz="UTC"))
    assert [x.id for x in sched.schedules()] == [s.id]


def test_preview_refuses_the_same_rules():
    with pytest.raises(ScheduleError, match="too often"):
        _scheduler().preview("* 9-17 * * 1-5", "UTC")
    assert parse_when("*/5 9-17 * * 1-5").minutes == list(range(0, 60, 5))
