"""Notification settings before the owner saves any: AMSG_TIMEZONE names the zone, and one this server doesn't
know falls back to UTC (as cost caps do) instead of breaking the settings page and every notification run."""

from datetime import datetime, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.notify import Notifier, NotifyPrefs, in_quiet_hours


@pytest.mark.parametrize("zone", ["PST", "Mars/Olympus_Mons", "../etc/passwd", "x" * 200],
                         ids=["abbreviation", "unknown", "path", "too-long"])
def test_unknown_owner_time_zone_falls_back_to_utc(monkeypatch, zone):
    monkeypatch.setenv("AMSG_TIMEZONE", zone)
    notifier = Notifier(Bus(Store()))

    prefs = notifier.prefs()
    assert prefs.tz == "UTC" and not prefs.enabled
    assert notifier.run()["reason"] == "off"
    assert notifier.preview()["waiting"] == 0


def test_saving_settings_works_after_an_unknown_owner_time_zone(monkeypatch):
    monkeypatch.setenv("AMSG_TIMEZONE", "PST")
    notifier = Notifier(Bus(Store()))
    saved = notifier.save_prefs(notifier.prefs().model_copy(update={"enabled": True, "email": "owner@example.com"}))
    assert saved.tz == "UTC"
    assert notifier.prefs().enabled and notifier.prefs().email == "owner@example.com"


def test_a_known_owner_time_zone_is_still_the_default(monkeypatch):
    monkeypatch.setenv("AMSG_TIMEZONE", "America/Los_Angeles")
    prefs = Notifier(Bus(Store())).prefs()
    assert prefs.tz == "America/Los_Angeles"
    quiet = prefs.model_copy(update={"quiet_start": "22:00", "quiet_end": "07:00"})
    # 08:00 UTC is midnight in Los Angeles (winter): inside quiet hours there, but not in UTC.
    at = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    assert in_quiet_hours(quiet, at)
    assert not in_quiet_hours(quiet.model_copy(update={"tz": "UTC"}), at)


def test_no_owner_time_zone_means_utc(monkeypatch):
    monkeypatch.delenv("AMSG_TIMEZONE", raising=False)
    assert Notifier(Bus(Store())).prefs() == NotifyPrefs(tz="UTC")
