"""A digest that reaches the owner on one channel is never sent there again when another channel fails."""

from datetime import datetime, timedelta, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.notify import CHANNEL_RETRIES, DeliveryError, Notifier, NotifyPrefs

UTC = timezone.utc


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Transport:
    """Records what it was handed; raises while `down` is set."""

    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, message):
        self.calls.append(message)
        if self.down:
            raise OSError("push service down")


def _setup(monkeypatch, push_down=True):
    clock = Clock(datetime(2026, 12, 22, 15, 0, tzinfo=UTC))
    monkeypatch.setattr("agentsmessenger.store.utcnow", clock)
    bus = Bus(Store())
    owner, _ = bus.register(AgentCard(name="owner-desk"))
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    email, push = Transport(), Transport()
    push.down = push_down
    n = Notifier(bus, clock=clock, transports={"email": email, "push": push})
    n.save_prefs(NotifyPrefs(enabled=True, email="owner@example.com", push=True, batch_s=60))
    return bus, owner, writer, n, clock, email, push


def _ask(bus, owner, writer, subject):
    tid = bus.send(owner, EnvelopeIn(intent=Intent.request, to=Address(capability="text.write"), subject=subject,
                                     payload={"task": subject})).thread_id
    bus.claim(writer, tid)
    bus.send(writer, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Which tone should I use?"))
    return tid


def test_email_is_not_resent_while_push_keeps_failing(monkeypatch):
    bus, owner, writer, n, clock, email, push = _setup(monkeypatch)
    _ask(bus, owner, writer, "launch email")
    clock.advance(seconds=61)
    outs = []
    for _ in range(21):  # the server ticks every ~20 s; push stays down for the whole time
        outs.append(n.run())
        clock.advance(seconds=21)
    assert len(email.calls) == 1  # before the fix, the same email went out again on every tick
    assert outs[0]["sent"] and outs[0]["reason"] == "partly_sent" and outs[0]["channels"] == ["email"]
    assert "push service down" in outs[0]["failed"]["push"]
    assert len(push.calls) == 1 + CHANNEL_RETRIES  # the failed channel is retried, but not forever
    assert n.run()["reason"] == "nothing_new"


def test_failed_channel_is_retried_alone_until_it_works(monkeypatch):
    bus, owner, writer, n, clock, email, push = _setup(monkeypatch)
    _ask(bus, owner, writer, "launch email")
    clock.advance(seconds=61)
    first = n.run()
    assert first["reason"] == "partly_sent"
    push.down = False
    clock.advance(seconds=21)
    out = n.run()
    assert out["retried"] == ["push"] and out["reason"] == "nothing_new"
    assert len(email.calls) == 1 and len(push.calls) == 2
    assert push.calls[-1]["id"] == first["digest"]["id"]  # the same digest, not a new one
    clock.advance(seconds=21)
    n.run()
    assert len(push.calls) == 2


def test_retry_stops_once_the_item_is_answered(monkeypatch):
    bus, owner, writer, n, clock, _, push = _setup(monkeypatch)
    tid = _ask(bus, owner, writer, "launch email")
    clock.advance(seconds=61)
    assert n.run()["reason"] == "partly_sent"
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="Use a warm tone."))
    assert bus.get_thread(tid).state.value != "waiting_human"
    clock.advance(seconds=21)
    n.run()
    assert len(push.calls) == 1


def test_a_digest_that_fails_everywhere_is_still_retried_whole(monkeypatch):
    bus, owner, writer, n, clock, email, push = _setup(monkeypatch)
    email.down = True
    _ask(bus, owner, writer, "launch email")
    clock.advance(seconds=61)
    assert n.run()["reason"] == "transport_failed"
    assert len(email.calls) == 1 and len(push.calls) == 1  # push is still tried when email fails first
    email.down = push.down = False
    clock.advance(seconds=21)
    assert n.run()["reason"] == "sent"
    assert len(email.calls) == 2 and len(push.calls) == 2


def test_deliver_reports_every_channel(monkeypatch):
    bus, owner, writer, n, clock, email, _ = _setup(monkeypatch)
    _ask(bus, owner, writer, "launch email")
    clock.advance(seconds=61)
    d = n.digest(n.waiting(), [], 1, clock())
    with pytest.raises(DeliveryError) as err:
        n.deliver(n.prefs(), d)
    assert err.value.delivered == ["email"] and list(err.value.failed) == ["push"]
    assert len(email.calls) == 1
