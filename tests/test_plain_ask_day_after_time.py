"""The assign box reads the day when it comes after the time: "by 9am friday" is Friday, not today."""

from datetime import datetime, timedelta, timezone

from agentsmessenger.plain_ask import understand

LA = "America/Los_Angeles"
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # Monday, 7:00 AM in Los Angeles


def at(text, now=NOW):
    return understand(text, [], now=now, tz=LA)


def test_weekday_after_the_time():
    assert at("send the report by 9am friday")["deadline"] == "2026-12-18T17:00:00+00:00"    # Friday 9 AM
    assert at("fix it by 5pm on Thursday")["deadline"] == "2026-12-18T01:00:00+00:00"        # Thursday 5 PM
    assert at("by 3pm, wednesday")["deadline"] == "2026-12-16T23:00:00+00:00"                # Wednesday 3 PM
    assert at("by 5 friday")["deadline"] == "2026-12-19T01:00:00+00:00"                      # "by 5" is 5 PM
    assert at("by 6am monday")["deadline"] == "2026-12-21T14:00:00+00:00"                    # passed today: next Monday


def test_today_tomorrow_and_tonight_after_the_time():
    assert at("by 9am tomorrow")["deadline"] == "2026-12-15T17:00:00+00:00"
    assert at("call them by 8 tonight")["deadline"] == "2026-12-15T04:00:00+00:00"           # 8 PM, not 8 AM
    assert at("by 12 tonight")["deadline"] == "2026-12-15T08:00:00+00:00"                    # the midnight ending today
    assert at("by 4pm today")["deadline"] == "2026-12-15T00:00:00+00:00"
    assert at("by 6am today")["deadline"] is None                                            # already past


def test_preview_names_the_day_it_read():
    got = at("send the report by 9am friday")
    assert got["understood"] == [{"what": "deadline", "words": "by 9am friday", "means": "Due Friday 9:00 AM"}]
    evening = at("by 9am tomorrow", now=NOW + timedelta(hours=12))  # 7 PM Monday
    assert [u["means"] for u in evening["understood"]] == ["Due tomorrow 9:00 AM"]


def test_day_before_the_time_and_plain_times_are_unchanged():
    assert at("by friday 9am")["deadline"] == "2026-12-18T17:00:00+00:00"
    assert at("fix it by 5pm")["deadline"] == "2026-12-15T01:00:00+00:00"
    assert at("fix it by 5pm, then tell me")["deadline"] == "2026-12-15T01:00:00+00:00"
    assert at("by 9am")["understood"][0]["words"] == "by 9am"
    assert at("written by the team on friday")["deadline"] is None
