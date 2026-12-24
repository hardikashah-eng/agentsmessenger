"""Quiet hours typed with another script's digits (full-width, Arabic-Indic) must not stop notifications.

The settings pattern's \\d matches any Unicode digit, and int() reads them, so "２２:００" used to be saved as is.
time.fromisoformat() then rejected it on every run, so nothing was ever sent once something was waiting.
"""

import json
from datetime import datetime, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent
from agentsmessenger.notify import PREFS_KEY, Notifier, NotifyPrefs, in_quiet_hours
from agentsmessenger.router import RouterConfig

UTC = timezone.utc


def _waiting_question(monkeypatch, at):
    """A messenger where one agent's question waits on the owner, stamped at `at`."""
    monkeypatch.setattr("agentsmessenger.store.utcnow", lambda: at)
    bus = Bus(Store(), router=RouterConfig(verify=True))
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    env = bus.send(None, EnvelopeIn(intent=Intent.request, text="Write the launch email", subject="launch email",
                                    payload={"task": "launch email"}))
    bus.claim(writer, env.thread_id)
    bus.send(writer, EnvelopeIn(intent=Intent.ask_human, thread_id=env.thread_id, text="Which tone should I use?"))
    return bus


@pytest.mark.parametrize("start,end", [("２２:００", "０７:３０"), ("٢٢:٠٠", "٠٧:٣٠"), ("२२:००", "०७:३०")])
def test_quiet_hours_are_kept_as_ascii(start, end):
    p = NotifyPrefs(tz="UTC", quiet_start=start, quiet_end=end)
    assert (p.quiet_start, p.quiet_end) == ("22:00", "07:30")
    assert in_quiet_hours(p, datetime(2026, 1, 1, 23, tzinfo=UTC))
    assert not in_quiet_hours(p, datetime(2026, 1, 1, 12, tzinfo=UTC))


def test_ascii_times_and_limits_are_unchanged():
    assert NotifyPrefs(quiet_start="22:00", quiet_end="07:30").quiet_start == "22:00"
    with pytest.raises(ValueError):
        NotifyPrefs(quiet_start="２５:００")


@pytest.mark.parametrize("hour,reason", [(12, "sent"), (23, "quiet_hours")])
def test_a_waiting_question_is_still_sent_or_held(monkeypatch, hour, reason):
    at = datetime(2026, 1, 1, hour, tzinfo=UTC)
    bus = _waiting_question(monkeypatch, at)
    n = Notifier(bus, clock=lambda: at)
    n.save_prefs(NotifyPrefs(enabled=True, email="owner@example.com", tz="UTC", batch_s=0,
                             quiet_start="２２:００", quiet_end="٠٧:٠٠"))
    assert n.run()["reason"] == reason


def test_settings_saved_before_the_fix_are_read_back_as_ascii(monkeypatch):
    at = datetime(2026, 1, 1, 23, tzinfo=UTC)
    bus = _waiting_question(monkeypatch, at)
    raw = {"enabled": True, "email": "owner@example.com", "tz": "UTC", "batch_s": 0,
           "quiet_start": "２２:００", "quiet_end": "０７:００"}
    bus.store.set_setting(PREFS_KEY, json.dumps(raw, ensure_ascii=False))
    n = Notifier(bus, clock=lambda: at)
    assert n.prefs().quiet_start == "22:00"
    assert n.run()["reason"] == "quiet_hours"
