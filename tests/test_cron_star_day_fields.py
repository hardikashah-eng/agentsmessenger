"""Cron day fields: a day-of-month or day-of-week written with a leading "*" (like */2) means a day must match both.

Vixie cron ORs the two day fields only when both are written as plain lists or ranges. When either one
starts with "*", it ANDs them: "0 9 */2 * 1" runs on Mondays that fall on an odd day of the month,
not on every odd day plus every Monday.
"""

from datetime import datetime, timezone

from agentsmessenger import Bus, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.schedules import ScheduleIn, Scheduler, describe, next_after, parse_cron

UTC = timezone.utc


def at(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def runs(expr: str, start: datetime, count: int) -> list[datetime]:
    rule, out = parse_cron(expr), []
    for _ in range(count):
        start = next_after(rule, start, "UTC")
        out.append(start)
    return out


def test_stepped_day_of_month_with_a_weekday_needs_both():
    got = runs("0 9 */2 * 1", at(2026, 12, 1), 4)
    assert got == [at(2026, 12, 7, 9), at(2026, 12, 21, 9), at(2027, 1, 11, 9), at(2027, 1, 25, 9)]
    assert all(r.weekday() == 0 and r.day % 2 == 1 for r in got)


def test_stepped_day_of_week_with_a_day_of_month_needs_both():
    # */2 in day-of-week is Sunday, Tuesday, Thursday, Saturday; the 1st must also be one of them.
    got = runs("0 9 1 * */2", at(2026, 12, 2), 3)
    assert got == [at(2027, 4, 1, 9), at(2027, 5, 1, 9), at(2027, 6, 1, 9)]  # Thursday, Saturday, Tuesday
    assert all(r.day == 1 and r.weekday() in (6, 1, 3, 5) for r in got)


def test_star_slash_one_day_field_means_any_day():
    assert parse_cron("0 9 */1 * 1").days_of_month is None
    assert parse_cron("0 9 */1 * 1").weekdays == [0]
    assert parse_cron("0 9 15 * */1").weekdays is None
    assert runs("0 9 */1 * 1", at(2026, 12, 1), 2) == [at(2026, 12, 7, 9), at(2026, 12, 14, 9)]


def test_plain_lists_in_both_day_fields_still_mean_either():
    rule = parse_cron("0 9 1 * 1")
    assert not rule.days_match_both
    assert runs("0 9 1 * 1", at(2026, 12, 28, 10), 2) == [at(2027, 1, 1, 9), at(2027, 1, 4, 9)]


def test_description_says_which_days():
    assert describe(parse_cron("0 9 1,15 * 5")) == "Every month on day 1, 15, and every Friday at 9:00 AM"
    assert describe(parse_cron("0 9 1-7 * */7")) == "Every Sunday that falls on day 1, 2, 3, 4, 5, 6, 7 of the month at 9:00 AM"


def test_scheduler_keeps_the_rule_across_a_restart(tmp_path):
    db = str(tmp_path / "m.db")
    now = at(2026, 12, 1)
    sched = Scheduler(Bus(Store(db), router=RouterConfig(verify=False)), clock=lambda: now)
    s = sched.create(ScheduleIn(task="Water the plants", when="0 9 */2 * 1", tz="UTC"))
    assert s.next_run_at == at(2026, 12, 7, 9)
    assert sched.preview("0 9 */2 * 1", tz="UTC", count=2)["next_runs"] == [at(2026, 12, 7, 9).isoformat(), at(2026, 12, 21, 9).isoformat()]
    again = Scheduler(Bus(Store(db), router=RouterConfig(verify=False)), clock=lambda: now)
    loaded = again.get(s.id)
    assert loaded.rule.days_match_both
    assert next_after(loaded.rule, at(2026, 12, 8), loaded.tz) == at(2026, 12, 21, 9)
