"""Schedules on the day clocks go back: every-hour rules run through the repeated hour, fixed times run once."""

from datetime import datetime, timezone

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, ThreadState
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import ScheduleIn, Scheduler, next_after, parse_when

UTC = timezone.utc
LA = "America/Los_Angeles"  # Nov 1 2026: 2:00 PDT (09:00 UTC) becomes 1:00 PST, so 1:00-1:59 happens twice


def at(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def runs(when: str, start: datetime, count: int, tz: str = LA) -> list[datetime]:
    out, t = [], start
    for _ in range(count):
        t = next_after(parse_when(when), t, tz)
        out.append(t)
    return out


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def test_every_15_minutes_runs_through_the_repeated_hour():
    got = runs("every 15 minutes", at(2026, 11, 1, 8, 30), 7)
    # 1:45 PDT, then 1:00-1:45 PST, then 2:00 PST: no hour-long gap.
    assert got == [at(2026, 11, 1, 8, 45), at(2026, 11, 1, 9), at(2026, 11, 1, 9, 15), at(2026, 11, 1, 9, 30),
                   at(2026, 11, 1, 9, 45), at(2026, 11, 1, 10), at(2026, 11, 1, 10, 15)]


def test_hourly_and_cron_every_hour_run_in_both_passes():
    assert runs("hourly", at(2026, 11, 1, 7, 30), 3) == [at(2026, 11, 1, 8), at(2026, 11, 1, 9), at(2026, 11, 1, 10)]
    assert runs("*/30 * * * *", at(2026, 11, 1, 8, 15), 4) == [
        at(2026, 11, 1, 8, 30), at(2026, 11, 1, 9), at(2026, 11, 1, 9, 30), at(2026, 11, 1, 10)]


def test_fixed_times_still_run_once():
    assert runs("every day at 1:30am", at(2026, 11, 1, 7), 2) == [at(2026, 11, 1, 8, 30), at(2026, 11, 2, 9, 30)]
    assert runs("every 2 hours", at(2026, 11, 1, 6), 2) == [at(2026, 11, 1, 7), at(2026, 11, 1, 10)]  # 0:00 PDT, 2:00 PST
    assert runs("30 1 * * *", at(2026, 11, 1, 8, 30), 1) == [at(2026, 11, 2, 9, 30)]


def test_spring_forward_adds_no_runs():
    # Mar 14 2027: 2:00 PST (10:00 UTC) becomes 3:00 PDT, so 2:00-2:59 doesn't exist.
    assert runs("every 15 minutes", at(2027, 3, 14, 9, 30), 4) == [
        at(2027, 3, 14, 9, 45), at(2027, 3, 14, 10), at(2027, 3, 14, 10, 15), at(2027, 3, 14, 10, 30)]


def test_scheduler_sends_each_run_of_the_repeated_hour():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    bus.register(AgentCard(name="writer", capabilities=["text.write", "summarize"]))
    clock = Clock(at(2026, 11, 1, 8, 40))
    sched = Scheduler(bus, clock=clock)
    s = sched.create(ScheduleIn(task="Summarize the build status and flag anything stuck", when="every 15 minutes", tz=LA))
    threads = []
    for now in (at(2026, 11, 1, 8, 45), at(2026, 11, 1, 9), at(2026, 11, 1, 9, 15)):  # 1:45 PDT, 1:00 PST, 1:15 PST
        clock.now = now
        assert sched.tick() == [s.id]
        s = sched.get(s.id)
        threads.append(s.last_thread_id)
        bus.set_state(None, s.last_thread_id, ThreadState.done)
    assert s.runs == 3 and len(set(threads)) == 3
    assert s.next_run_at == at(2026, 11, 1, 9, 30)
