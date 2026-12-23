"""A long A2A skill id cut to 64 characters must not end in `-`."""

from agentsmessenger import Bus, Store
from agentsmessenger.capability_cards import card_from_a2a, capability_id, plain
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard
from agentsmessenger.router import RouterConfig

# 63 letters, then a space: the space becomes `-` at position 64, right where the cut falls.
LONG_ID = "a" * 63 + " summarize"


def test_cut_does_not_leave_a_trailing_dash():
    cid = capability_id(LONG_ID)
    assert cid == "a" * 63
    assert not cid.endswith("-")
    assert capability_id("x" * 63 + "!!!rest") == "x" * 63


def test_short_and_leading_ids_unchanged():
    assert capability_id("  draft email ") == "draft-email"
    assert capability_id("--inbox triage--") == "inbox-triage"
    assert capability_id("b" * 70) == "b" * 64
    assert capability_id("!!!") == ""


def test_registered_capability_has_no_trailing_dash():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    parts = card_from_a2a({"name": "Long", "skills": [{"id": LONG_ID, "name": "Summarize"}]})
    record, _token = bus.register(AgentCard(name="long-skill", vendor="test", capabilities=parts["capabilities"],
                                            skills=parts["skills"]))
    assert record.capabilities == ["a" * 63]
    assert [s.id for s in record.skills] == ["a" * 63]
    assert [g["capability"] for g in plain(record)["good_at"]] == ["a" * 63]
