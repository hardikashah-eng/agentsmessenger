"""Sealed bids must carry a usable ETA and price, so one bad bid cannot stall auctions or the router tick."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import math
from datetime import timedelta

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, utcnow


@pytest.fixture
def auction():
    """A bus with one open auction and three invited coders: (bus, thread id, [coder records])."""
    bus = Bus(Store(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user", capabilities=[]))
    coders = [bus.register(AgentCard(name=f"coder-{i}", capabilities=["code.task"]))[0] for i in range(3)]
    env = bus.send(user, EnvelopeIn(to=Address(capability="code.task"), intent=Intent.request, payload={"x": 1},
                                    bidding="auction"))
    assert bus.get_thread(env.thread_id).market["status"] == "open"
    return bus, env.thread_id, coders


@pytest.mark.parametrize("eta_s", [-600.0, -0.5, math.inf, math.nan, 1e15])
def test_unusable_eta_is_refused(auction, eta_s):
    bus, tid, coders = auction
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coders[0], tid, 0.02, eta_s=eta_s)
    assert e.value.status == 422 and e.value.code == "bad_bid"
    assert not bus.get_thread(tid).market["bids"]


@pytest.mark.parametrize("price", [math.nan, math.inf])
def test_non_finite_price_is_refused(auction, price):
    bus, tid, coders = auction
    with pytest.raises(GuardError) as e:
        bus.submit_bid(coders[0], tid, price, eta_s=60)
    assert e.value.status == 422 and e.value.code == "bad_bid"


def test_good_bids_still_work_and_zero_eta_means_no_estimate(auction):
    bus, tid, coders = auction
    assert bus.submit_bid(coders[0], tid, 0.02, eta_s=60)["accepted"]
    assert bus.submit_bid(coders[1], tid, 0.03, eta_s=0)["accepted"]
    assert bus.get_thread(tid).market["bids"][coders[1].id]["eta_at"] is None


def test_a_stored_negative_eta_does_not_crash_the_auction(auction):
    """Bids saved before validation existed: ranking ignores the unusable ETA instead of failing on it."""
    bus, tid, coders = auction
    bus.submit_bid(coders[0], tid, 0.02, eta_s=60)
    t = bus.get_thread(tid)
    t.market["bids"][coders[1].id] = {**t.market["bids"][coders[0].id], "eta_s": -600.0}
    bus.store.save_thread(t)
    bus.tick(utcnow() + timedelta(seconds=60))
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == coders[0].id
