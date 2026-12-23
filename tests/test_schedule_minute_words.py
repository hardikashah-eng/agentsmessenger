"""A schedule's plain-language description must match when it really runs.

Cron "0,5 * * * *" runs at :00 and :05 each hour, but was described as "Every 30 minutes", because the
description divided 60 by the number of minutes without checking they were evenly spaced. A rule limited to
some months that runs every few hours lost its months ("Every 6 hours").
"""

from datetime import datetime, timezone

import pytest

from agentsmessenger.schedules import describe, next_after, parse_cron, parse_when


@pytest.mark.parametrize("expr, words", [
    ("0,5 * * * *", "Every hour at :00, :05"),
    ("*/25 * * * *", "Every hour at :00, :25, :50"),
    ("0,10,20 * * * *", "Every hour at :00, :10, :20"),
    ("0,20,45 * * * *", "Every hour at :00, :20, :45"),
])
def test_uneven_minutes_are_listed_not_called_an_interval(expr: str, words: str) -> None:
    assert describe(parse_cron(expr)) == words


@pytest.mark.parametrize("expr, words", [
    ("*/15 * * * *", "Every 15 minutes"),
    ("0,30 * * * *", "Every 30 minutes"),
    ("*/20 * * * *", "Every 20 minutes"),
    ("5,35 * * * *", "Every 30 minutes from :05"),
    ("3-59/5 * * * *", "Every 5 minutes from :03"),
    ("15 * * * *", "Every hour at :15"),
])
def test_evenly_spaced_minutes_still_read_as_an_interval(expr: str, words: str) -> None:
    assert describe(parse_cron(expr)) == words


def test_plain_word_intervals_are_unchanged() -> None:
    assert describe(parse_when("every 5 minutes")) == "Every 5 minutes"
    assert describe(parse_when("every 30 minutes")) == "Every 30 minutes"
    assert describe(parse_when("hourly")) == "Every hour at :00"
    assert describe(parse_when("every 6 hours")) == "Every 6 hours"


def test_description_agrees_with_the_runs() -> None:
    """The runs of "0,5 * * * *" are five and fifty-five minutes apart, as the description now says."""
    rule = parse_cron("0,5 * * * *")
    at = datetime(2026, 12, 24, 9, 1, tzinfo=timezone.utc)
    runs = []
    for _ in range(3):
        at = next_after(rule, at, "UTC")
        runs.append(at.strftime("%H:%M"))
    assert runs == ["09:05", "10:00", "10:05"]
    assert "Every 30 minutes" not in describe(rule)


def test_every_few_hours_keeps_its_months() -> None:
    words = describe(parse_cron("0 */6 * 1 *"))
    assert words != "Every 6 hours"
    assert words.endswith("in months 1")
    assert describe(parse_cron("0 */6 * * *")) == "Every 6 hours"
