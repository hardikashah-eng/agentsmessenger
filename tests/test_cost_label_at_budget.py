"""A task that spent exactly its budget reads as used up, not over: the guards never let spend pass it."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.costs import cost_label
from agentsmessenger.guards import GuardError
from agentsmessenger.models import Address, AgentCard, EnvelopeIn


def spend(budget, costs):
    """Start a task with `budget`, have one agent report each cost in `costs`, and return the thread."""
    bus = Bus(Store())
    worker, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    tid = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="text.write"), budget_usd=budget)).thread_id
    bus.claim(worker, tid)
    for cost in costs:
        bus.send(worker, EnvelopeIn(intent="inform", thread_id=tid, text="progress", cost_usd=cost))
    return bus, worker, tid


@pytest.mark.parametrize("budget,costs", [(0.05, [0.025, 0.025]), (0.3, [0.1, 0.2]), (0.2, [0.2])])
def test_spending_the_whole_budget_is_not_over(budget, costs):
    bus, _, tid = spend(budget, costs)
    label = cost_label(bus.get_thread(tid))
    assert label.endswith(f"100% of the ${budget:.2f} budget (budget used up)")
    assert "(over)" not in label


def test_the_message_that_would_go_over_is_refused_and_the_label_stays_used_up():
    bus, worker, tid = spend(0.05, [0.05])
    with pytest.raises(GuardError) as refused:
        bus.send(worker, EnvelopeIn(intent="inform", thread_id=tid, text="one more", cost_usd=0.001))
    assert refused.value.code == "budget_exceeded"
    assert cost_label(bus.get_thread(tid)).endswith("(budget used up)")


def test_spend_past_the_budget_still_reads_over():
    bus, _, tid = spend(0.05, [0.042])
    t = bus.get_thread(tid)
    assert cost_label(t).endswith("84% of the $0.05 budget (near the limit)")
    t.spent_usd = 0.0500001  # e.g. recorded before the budget was lowered
    assert cost_label(t).endswith("(over)")
    t.spent_usd = 0.06
    assert cost_label(t) == "$0.06 · 120% of the $0.05 budget (over)"
