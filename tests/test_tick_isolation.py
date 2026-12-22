"""One thread whose tick step keeps failing must not stop the router's work on every other thread, or the schedules."""

import logging
import sqlite3
from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, utcnow
from agentsmessenger.router import RouterConfig


def make_bus(**market):
    bus = Bus(Store(), router=RouterConfig(claim_timeout_s=30, verify=False), market=MarketConfig(explore_rate=0, **market))
    user, _ = bus.register(AgentCard(name="user"))
    for name in ("a-coder", "b-coder"):
        bus.register(AgentCard(name=name, capabilities=["code.task"], vendor="test"))
    return bus, user


def ask(bus, user, task, bidding=None):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": task}, bidding=bidding)
    return bus.send(user, env).thread_id


def failing_for(bus, monkeypatch, name, bad_tid):
    """Make bus.<name> raise for one thread only, the way a locked database or a corrupt row would."""
    real = getattr(bus, name)

    def step(t, *a, **kw):
        if t.id == bad_tid:
            raise sqlite3.OperationalError("database is locked")
        return real(t, *a, **kw)

    monkeypatch.setattr(bus, name, step)


def test_a_reroute_that_fails_for_one_thread_does_not_stop_the_others(monkeypatch, caplog):
    bus, user = make_bus()
    bad, good = ask(bus, user, "add(a, b)"), ask(bus, user, "sub(a, b)")
    first = {tid: bus.get_thread(tid).assigned_to for tid in (bad, good)}
    failing_for(bus, monkeypatch, "reroute", bad)

    with caplog.at_level(logging.ERROR, logger="agentsmessenger.router"):
        acted = bus.tick(utcnow() + timedelta(seconds=31))  # nobody picked either up

    assert acted == [good]  # the healthy thread was still moved on; the broken one is not reported as done
    assert bus.get_thread(good).assigned_to not in (None, first[good])
    assert bus.get_thread(bad).assigned_to == first[bad]  # left as it was, to be tried again next tick
    assert any(bad in r.getMessage() for r in caplog.records)  # and the failure names the thread


def test_an_auction_that_fails_to_close_does_not_block_other_auctions_or_reroutes(monkeypatch):
    bus, user = make_bus(auction_window_s=10)
    bad, good = ask(bus, user, "add(a, b)", bidding="auction"), ask(bus, user, "sub(a, b)", bidding="auction")
    failing_for(bus, monkeypatch, "close_auction", bad)

    acted = bus.tick(utcnow() + timedelta(seconds=11))

    assert acted == [good]
    assert bus.get_thread(good).market["status"] != "open" and bus.get_thread(good).assigned_to
    assert bus.get_thread(bad).market["status"] == "open"  # still waiting to close on a later tick


def test_safe_tick_logs_instead_of_raising_so_the_schedules_still_run(monkeypatch, caplog):
    bus, _ = make_bus()

    def broken(*_a, **_kw):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(bus.store, "threads_in_states", broken)
    with caplog.at_level(logging.ERROR, logger="agentsmessenger.router"):
        assert bus.safe_tick() is None  # the server's loop goes on to scheduler.safe_tick() after this
    assert any("router tick failed" in r.getMessage() for r in caplog.records)
