"""Memory delta reads with a `since` revision or page size outside SQLite's 64-bit integer range."""

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, MemoryWrite

SQLITE_MAX = 2**63 - 1


def _bus_with_items():
    bus = Bus(Store())
    agent, _ = bus.register(AgentCard(name="alpha"))
    kept = bus.remember(agent, MemoryWrite(key="kept", value=1))
    gone = bus.remember(agent, MemoryWrite(key="gone", value=2))
    bus.forget(agent, gone.id)
    return bus, agent, kept, gone


def test_since_past_sqlite_range_reads_nothing_newer():
    bus, agent, _, _ = _bus_with_items()
    assert not bus.store.visible_memory(None, since=SQLITE_MAX + 1)
    assert not bus.store.visible_memory(agent.id, since=10**30)
    assert not bus.list_memory(agent, since=10**30)


def test_since_at_the_bound_still_works_and_small_since_keeps_tombstones():
    bus, agent, kept, gone = _bus_with_items()
    assert not bus.store.visible_memory(None, since=SQLITE_MAX)
    delta = bus.store.visible_memory(agent.id, since=0)
    assert {m.id for m in delta} == {kept.id, gone.id}
    assert [m.deleted for m in delta if m.id == gone.id] == [True]


def test_since_below_sqlite_range_reads_everything():
    bus, agent, kept, gone = _bus_with_items()
    assert {m.id for m in bus.store.visible_memory(agent.id, since=-(10**30))} == {kept.id, gone.id}


def test_huge_page_size_does_not_overflow():
    bus, agent, kept, _ = _bus_with_items()
    assert [m.id for m in bus.store.visible_memory(agent.id, limit=10**30)] == [kept.id]
