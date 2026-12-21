"""Inbox paging past capability broadcasts that another agent already took.

The store drops a broadcast from an agent's inbox once someone else owns its thread.
That filter ran after the SQL LIMIT, so a full page of taken broadcasts came back
empty: polling, check-in and the SSE stream all read that as "nothing new", kept
their cursor in front of the page and never saw the messages after it."""

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn
from agentsmessenger.router import RouterConfig


def _pool(taken: int):
    """Two agents share a capability; `winner` claims `taken` broadcasts, then a direct message goes to `loser`."""
    bus = Bus(Store(), router=RouterConfig(enabled=False, verify=False))
    planner, _ = bus.register(AgentCard(name="planner"))
    winner, _ = bus.register(AgentCard(name="winner", capabilities=["pdf.extract"]))
    loser, _ = bus.register(AgentCard(name="loser", capabilities=["pdf.extract"]))
    for i in range(taken):
        env = bus.send(planner, EnvelopeIn(intent="request", to=Address(capability="pdf.extract"),
                                           payload={"i": i}, subject=f"job {i}"))
        bus.claim(winner, env.thread_id)
    direct = bus.send(planner, EnvelopeIn(intent="request", to=Address(agent="loser"), payload={}, subject="for loser"))
    return bus, loser, direct


def test_inbox_reads_past_a_full_page_of_taken_broadcasts():
    bus, loser, direct = _pool(taken=5)
    assert [d.envelope.seq for d in bus.inbox(loser, 0, 3)] == [direct.seq]


def test_check_in_cursor_moves_past_taken_broadcasts():
    bus, loser, direct = _pool(taken=5)
    first = bus.check_in(loser, limit=3)
    assert [d.envelope.seq for d in first["new"]] == [direct.seq]
    assert first["cursor"] == direct.seq
    assert bus.check_in(loser, limit=3)["new"] == []


def test_inbox_still_honours_limit_and_open_broadcasts():
    bus, loser, _ = _pool(taken=2)
    planner = bus.resolve_agent("planner")
    opened = [bus.send(planner, EnvelopeIn(intent="request", to=Address(capability="pdf.extract"),
                                           payload={"i": i}, subject=f"open {i}")).seq for i in range(3)]
    got = [d.envelope.seq for d in bus.inbox(loser, 0, 2)]
    assert len(got) == 2
    rest = [d.envelope.seq for d in bus.inbox(loser, got[-1], 100)]
    assert set(opened) <= set(got + rest)
