"""The assign box reads a budget written with thousands separators, and never reads part of an amount as the budget.

"budget of $1,500" used to be understood as "Up to $1.00": the amount stopped at the comma. "$2k", "$5 thousand"
and "$1.500" were read as $2, $5 and $1.50 the same way.
"""

from datetime import datetime, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard
from agentsmessenger.plain_ask import AskBody, send, understand
from agentsmessenger.router import RouterConfig

LA = "America/Los_Angeles"
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # Monday, 7:00 AM in Los Angeles


def _budget(text: str) -> float | None:
    return understand(text, [], now=NOW, tz=LA)["budget_usd"]


@pytest.mark.parametrize("text, usd", [
    ("build the landing page, budget of $1,500", 1500.0),
    ("budget of $1,500, as cheap as possible", 1500.0),
    ("no more than 1,200 dollars", 1200.0),
    ("up to $12,000.50 for the whole migration", 12000.5),
    ("under $ 2,500", 2500.0),
    ("at most $1,000,000", 1_000_000.0),
])
def test_thousands_separators_are_part_of_the_amount(text, usd):
    assert _budget(text) == usd


@pytest.mark.parametrize("text", ["under $2k", "max $3M", "under $5 thousand", "budget of $2 million", "under $1.500",
                                  "under $1,50"])
def test_an_amount_it_cannot_read_whole_is_no_budget(text):
    got = understand(text, [], now=NOW, tz=LA)
    assert got["budget_usd"] is None
    assert not [u for u in got["understood"] if u["what"] == "budget"]


@pytest.mark.parametrize("text, usd", [
    ("summarize this, under $2.50, as cheap as possible", 2.5),
    ("under $2.50.", 2.5),
    ("no more than $1 and be thorough", 1.0),
    ("budget of 3 dollars", 3.0),
    ("under $5 more or less", 5.0),
    ("fix the tests under $0.10", 0.1),
])
def test_plain_amounts_read_as_before(text, usd):
    assert _budget(text) == usd


def test_the_preview_line_shows_the_whole_amount_and_other_phrases_still_read():
    got = understand("@nobody fix the checkout by 5pm, budget of $1,500, as cheap as possible", [], now=NOW, tz=LA)
    assert [u["means"] for u in got["understood"]] == ["Cheapest agent", "Up to $1500.00", "Due today 5:00 PM"]
    assert got["deadline"] == "2026-12-15T01:00:00+00:00"


def test_sending_gives_the_named_agent_the_whole_budget():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    bus.register(AgentCard(name="coder", capabilities=["code"], vendor="test", cost_hint_usd=40.0))
    out = send(bus, AskBody(text="@coder build the checkout page, budget of $1,500", tz=LA))
    t = bus.get_thread(out["thread_id"])
    assert out["budget_usd"] == 1500.0 and t.budget_usd == 1500.0  # was $1, under coder's $40 price: refused
    assert t.assigned_to == bus.store.get_agent("coder").id
