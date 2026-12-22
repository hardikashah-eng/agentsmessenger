"""A request closed while bidding is open stays closed: late bids can't reopen it, award it or charge for it."""

from datetime import timedelta

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig


def auction_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(mode="auction", explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coders = [bus.register(AgentCard(name=n, capabilities=["code.task"], cost_hint_usd=0.02))[0] for n in ("ada", "bob")]
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "f"})).thread_id
    assert bus.get_thread(tid).market["status"] == "open"
    return bus, user, coders, tid


def work_copies(bus, tid):
    return [m for m in bus.store.thread_messages(tid) if m.intent == Intent.request and m.sender == "system"
            and m.payload.get("kind") != "bid_call"]


@pytest.mark.parametrize("closer", ["creator", "observer"])
def test_bids_after_cancel_do_not_reopen_or_award(closer):
    bus, user, (ada, bob), tid = auction_bus()
    bus.set_state(user if closer == "creator" else None, tid, ThreadState.failed, "no longer needed")

    for coder in (ada, bob):
        with pytest.raises(GuardError) as e:
            bus.submit_bid(coder, tid, 0.01, eta_s=60)
        assert e.value.code == "thread_closed"

    t = bus.get_thread(tid)
    assert t.state == ThreadState.failed and t.assigned_to is None
    assert not work_copies(bus, tid)
    assert "award" not in t.market


def test_closing_a_cancelled_auction_awards_nothing_and_charges_nothing():
    bus, user, (ada, bob), tid = auction_bus()
    bus.submit_bid(ada, tid, 0.01, eta_s=60)  # one bid in before the request is cancelled
    bus.set_state(user, tid, ThreadState.failed, "no longer needed")

    closed = bus.close_auction(bus.get_thread(tid), "the bidding window ended")
    assert closed.state == ThreadState.failed and closed.assigned_to is None
    assert closed.market["status"] == "canceled" and "award" not in closed.market
    assert not work_copies(bus, tid)
    with pytest.raises(GuardError):
        bus.claim(ada, tid)
    with pytest.raises(GuardError):
        bus.claim(bob, tid)
    assert bus.store.balance(user.id) == 0 and not bus.store.ledger()


def test_open_auction_still_awards_when_every_invited_agent_bids():
    bus, _, (ada, bob), tid = auction_bus()
    bus.submit_bid(ada, tid, 0.01, eta_s=60)
    bus.submit_bid(bob, tid, 0.03, eta_s=60)
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == ada.id and t.state == ThreadState.open
    assert len(work_copies(bus, tid)) == 1


def test_bids_on_a_paused_request_wait_for_it_to_resume():
    bus, _, (ada, bob), tid = auction_bus()
    bus.human_pause_thread(tid, True, "checking the ask")
    bus.submit_bid(ada, tid, 0.01, eta_s=60)
    bus.submit_bid(bob, tid, 0.03, eta_s=60)
    t = bus.get_thread(tid)
    assert t.state == ThreadState.paused and t.market["status"] == "open" and not work_copies(bus, tid)

    bus.human_pause_thread(tid, False)
    bus.tick(utcnow() + timedelta(seconds=30))  # the 15 s bidding window has ended; the 90 s claim window has not
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == ada.id and t.state == ThreadState.open
    assert len(work_copies(bus, tid)) == 1
