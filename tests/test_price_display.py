"""Sub-cent prices read the same in thread summaries and estimate checks as on the cost pages (costs.money)."""

from agentsmessenger import Bus, Store
from agentsmessenger.costs import cost_label, money
from agentsmessenger.guards import GuardConfig
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig

PRICE = 0.0042  # a typical small-model request: $0.0042, not "$0.004"


def make_bus(mode="instant", default_budget=5.0):
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode=mode),
              guard_config=GuardConfig(default_thread_budget_usd=default_budget))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=PRICE, eta_hint_s=60))
    return bus, user, coder


def ask(bus, user, budget=None):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"},
                     budget_usd=budget)
    return bus.send(user, env).thread_id


def finish(bus, coder, tid, cost=PRICE):
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}, cost_usd=cost))
    bus.set_state(coder, tid, ThreadState.done)


def system_texts(bus, tid, event):
    return [m.text for m in bus.store.thread_messages(tid) if (m.payload or {}).get("event") == event]


def test_summary_shows_spend_and_pay_with_the_shared_formatter():
    bus, user, coder = make_bus()
    tid = ask(bus, user, budget=1)
    finish(bus, coder, tid)
    summary = bus.context_pack(None, tid).summary
    assert "spent $0.0042 of $1.00." in summary, summary
    assert "Paid $0.0042 on approval." in summary, summary
    assert money(PRICE) in cost_label(bus.get_thread(tid))  # the cost pages say the same amount


def test_summary_without_a_budget_keeps_sub_cent_spend():
    bus, user, coder = make_bus(default_budget=None)
    tid = ask(bus, user)
    assert bus.get_thread(tid).budget_usd is None
    finish(bus, coder, tid, cost=0.0004)
    summary = bus.context_pack(None, tid).summary
    assert "spent $0.0004 (no budget)." in summary, summary  # was "$0.00 (no budget)"


def test_estimate_check_shows_cost_and_price_in_full():
    bus, user, coder = make_bus()
    tid = ask(bus, user)
    finish(bus, coder, tid)
    check = system_texts(bus, tid, "estimate_check")
    assert len(check) == 1
    assert "cost $0.0042 vs price $0.0042" in check[0], check[0]  # was "cost $0.004 vs price $0.004"


def test_summary_names_the_auction_price_in_full():
    bus, user, coder = make_bus(mode="auction")
    tid = ask(bus, user, budget=1)
    assert bus.get_thread(tid).market.get("status") == "open"
    bus.submit_bid(coder, tid, price_usd=PRICE, eta_s=60)  # the only invitee: the auction closes
    summary = bus.context_pack(None, tid).summary
    assert "Awarded to coder at $0.0042." in summary, summary  # was "at $0.004"
