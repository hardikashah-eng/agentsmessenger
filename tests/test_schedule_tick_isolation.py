"""One schedule that fails in an unexpected way must not stop the others, and must not fail again on every tick."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import datetime, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import PREFIX, ScheduleIn, Scheduler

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
    clock = Clock(at(2026, 12, 14, 15, 0))
    return bus, Scheduler(bus, clock=clock), clock


def test_an_unexpected_send_error_does_not_stop_later_schedules(setup, monkeypatch):
    bus, sched, clock = setup
    bad = sched.create(ScheduleIn(task="Rotate the broken report", when="every day at 9", tz="UTC"))
    good = sched.create(ScheduleIn(task="Summarize the build status", when="every day at 10", tz="UTC"))
    real_send = bus.send

    def send(sender, env):
        if env.text == bad.task:
            raise RuntimeError("database is locked")
        return real_send(sender, env)

    monkeypatch.setattr(bus, "send", send)
    clock.now = at(2026, 12, 15, 10, 30)  # both are due; the failing one sorts first
    sched.tick()

    good = sched.get(good.id)
    assert good.last_status == "no_agent" and good.next_run_at == at(2026, 12, 16, 10)  # it still got its turn
    bad = sched.get(bad.id)
    assert bad.last_status == "error" and "server log" in bad.last_error
    assert bad.next_run_at == at(2026, 12, 16, 9) and not bad.paused  # moved on, so it isn't retried every tick
    assert sched.tick() == []  # nothing is due again until tomorrow


def test_a_schedule_whose_next_run_cannot_be_worked_out_is_paused(setup):
    bus, sched, clock = setup
    broken = sched.create(ScheduleIn(task="Check the night jobs", when="every day at 9", tz="UTC"))
    good = sched.create(ScheduleIn(task="Summarize the build status", when="every day at 10", tz="UTC"))
    # A time zone this machine no longer knows, e.g. a database restored onto a host without that tzdata entry.
    stored = broken.model_copy(update={"tz": "Mars/Olympus_Mons"})
    bus.store.set_setting(PREFIX + broken.id, stored.model_dump_json())
    clock.now = at(2026, 12, 15, 10, 30)
    sched.tick()

    assert sched.get(good.id).next_run_at == at(2026, 12, 16, 10)
    broken = sched.get(broken.id)
    assert broken.paused and broken.next_run_at is None
    assert broken.last_status == "error" and "paused" in broken.last_error
    assert sched.tick() == []  # paused, so it is not tried again
