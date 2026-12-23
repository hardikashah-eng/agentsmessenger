"""A restarted bidder doesn't re-run its custom bid handler for auctions that are over.

Agent.run() starts a new process at inbox cursor 0, so a restarted agent sees every call for bids it
ever got. The server refuses a bid on a closed auction, but the agent's @agent.bids() handler (often a
model call to price the work) ran again first, for every old call. These tests drive an in-process Bus
through a minimal client (no server needed).
"""

from __future__ import annotations

from typing import Any, Callable

from agentsmessenger import Bus, Store
from agentsmessenger.agent import Agent, Bid
from agentsmessenger.client import MessengerError
from agentsmessenger.guards import Forbidden, GuardError, NotFound
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, AgentRecord, EnvelopeIn


class _InProcessClient:
    """The Client calls a bidder makes, answered by a Bus in this process."""

    def __init__(self, bus: Bus, agent: AgentRecord, thread_reads_fail: bool = False) -> None:
        self.bus = bus
        self.agent = agent
        self.thread_reads_fail = thread_reads_fail
        self.bids: list[tuple[str, float]] = []

    def _call(self, fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        try:
            return fn(*args, **kw)
        except GuardError as e:
            raise MessengerError(e.status, {"error": e.code, "message": e.message}) from e
        except Forbidden as e:
            raise MessengerError(403, str(e)) from e
        except NotFound as e:
            raise MessengerError(404, str(e)) from e

    def me(self) -> dict[str, Any]:
        return self.bus.store.get_agent(self.agent.id).model_dump(mode="json")

    def thread(self, thread_id: str) -> dict[str, Any]:
        if self.thread_reads_fail:
            raise MessengerError(503, "unavailable")
        t = self._call(self.bus.get_thread, thread_id)
        return self.bus.redact(t, self.agent.id).model_dump(mode="json")

    def bid(self, thread_id: str, price_usd: float, eta_s: float | None = None, plan: str = "",
            confidence: float | None = None, tokens_est: int | None = None, eta_at: str | None = None) -> dict[str, Any]:
        assert eta_at is None
        self.bids.append((thread_id, price_usd))
        return self._call(self.bus.submit_bid, self.agent, thread_id, price_usd, eta_s, plan, confidence, tokens_est)

    def inbox_from_start(self) -> list[dict[str, Any]]:
        """What a new process's listen() replays: the whole inbox from cursor 0."""
        return [d.model_dump(mode="json") for d in self.bus.inbox(self.agent, 0, 500)]


class _Bidder:
    """An agent with a custom bid handler that counts its calls."""

    def __init__(self, client: _InProcessClient, price: float) -> None:
        self.client = client
        self.price = price
        self.calls: list[str] = []

    def start(self) -> None:
        """One process lifetime: a fresh Agent that replays its inbox, then waits for the bids it started."""
        agent = Agent(self.client)  # type: ignore[arg-type]

        @agent.handles("code.task")
        def work(payload: dict[str, Any], task: Any) -> dict[str, Any]:
            del payload, task
            return {}

        @agent.bids()
        def price(payload: dict[str, Any], task: Any) -> Bid:
            del payload
            self.calls.append(task.thread_id)  # stands in for a model call that prices the work
            return Bid(self.price, 60, "will do")

        assert work is agent.handlers["code.task"] and price is agent.bidder
        for delivery in self.client.inbox_from_start():
            if (delivery.get("route") or {}).get("kind") == "bid_call":
                agent._dispatch(delivery)  # pylint: disable=protected-access  # drive the agent without a listen loop
        agent._pool.shutdown(wait=True)  # pylint: disable=protected-access  # wait for the bids it started


def _setup() -> tuple[Bus, AgentRecord, AgentRecord, AgentRecord]:
    bus = Bus(Store(), market=MarketConfig(explore_rate=0, auction_window_s=600))
    asker, _ = bus.register(AgentCard(name="asker", capabilities=[], owner="ann"))
    one, _ = bus.register(AgentCard(name="one", capabilities=["code.task"], owner="oli", cost_hint_usd=0.02))
    two, _ = bus.register(AgentCard(name="two", capabilities=["code.task"], owner="tam", cost_hint_usd=0.03))
    for a in (asker, one, two):
        bus.store.touch(a.id)
    return bus, asker, one, two


def _auction(bus: Bus, asker: AgentRecord) -> str:
    req = bus.send(asker, EnvelopeIn(intent="request", to={"capability": "code.task"}, payload={"x": 1},
                                     bidding="auction"))
    t = bus.get_thread(req.thread_id)
    assert t.market.get("status") == "open", t.market
    return t.id


def test_live_bid_call_runs_the_handler_once() -> None:
    bus, asker, one, two = _setup()
    tid = _auction(bus, asker)
    assert {one.id, two.id} <= set(bus.get_thread(tid).market["invited"])
    bidder = _Bidder(_InProcessClient(bus, one), 0.02)
    bidder.start()
    assert bidder.calls == [tid]
    assert one.id in bus.get_thread(tid).market["bids"]


def test_restarted_bidder_skips_a_closed_auction() -> None:
    bus, asker, one, two = _setup()
    tid = _auction(bus, asker)
    first = _Bidder(_InProcessClient(bus, one), 0.02)
    first.start()
    _Bidder(_InProcessClient(bus, two), 0.03).start()  # every invitee bid: the auction closes
    assert bus.get_thread(tid).market["status"] == "awarded"

    first.start()  # the agent's process restarts and replays its inbox from 0
    assert first.calls == [tid]  # no second model call for an auction that is over
    assert len(first.client.bids) == 1


def test_restarted_bidder_skips_an_auction_it_already_bid_on() -> None:
    bus, asker, one, _ = _setup()
    tid = _auction(bus, asker)
    bidder = _Bidder(_InProcessClient(bus, one), 0.02)
    bidder.start()
    bidder.start()  # restarted while the auction is still open: its sealed bid is already in
    assert bidder.calls == [tid]
    assert bus.get_thread(tid).market["status"] == "open"
    assert bus.get_thread(tid).market["bids"][one.id]["price_usd"] == 0.02


def test_unreadable_thread_still_bids() -> None:
    bus, asker, one, _ = _setup()
    tid = _auction(bus, asker)
    bidder = _Bidder(_InProcessClient(bus, one, thread_reads_fail=True), 0.02)
    bidder.start()  # fail open: the server still refuses a bid that's too late
    assert bidder.calls == [tid]
    assert one.id in bus.get_thread(tid).market["bids"]
