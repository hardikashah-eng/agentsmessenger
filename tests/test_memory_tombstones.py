"""Deleting a shared memory item leaves a tombstone that the agents and threads it was shared with can see."""

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, MemoryWrite


def _setup():
    bus = Bus(Store())
    alpha, _ = bus.store.register_agent(AgentCard(name="alpha", capabilities=[]))
    beta, _ = bus.store.register_agent(AgentCard(name="beta", capabilities=[]))
    gamma, _ = bus.store.register_agent(AgentCard(name="gamma", capabilities=[]))
    return bus, alpha, beta, gamma


def _changes(bus, reader, cursor):
    return [(i.id, i.deleted) for i in bus.list_memory(reader, since=cursor)]


def test_agent_grantee_sees_tombstone_of_deleted_shared_item():
    bus, alpha, beta, gamma = _setup()
    item = bus.remember(alpha, MemoryWrite(key="plan", value=["step 1"], visibility="shared", shared_with=["beta"]))
    cursor = max(i.rev for i in bus.list_memory(beta))
    bus.forget(alpha, item.id)

    assert _changes(bus, beta, cursor) == [(item.id, True)]
    tomb = bus.list_memory(beta, since=cursor)[0]
    assert tomb.value is None and tomb.shared_with == [] and tomb.threads == []  # grants stay hidden
    assert not _changes(bus, gamma, cursor)  # never shared with gamma, so no tombstone either
    assert not bus.list_memory(beta)  # plain listings still leave deleted items out


def test_thread_participant_sees_tombstone_of_deleted_shared_item():
    bus, alpha, beta, _ = _setup()
    t = bus.store.create_thread(subject="research", creator=alpha.id, capability=None, budget_usd=None, deadline=None)
    bus.store.add_participant(t, beta.id)
    item = bus.remember(alpha, MemoryWrite(key="brief", value="notes", visibility="shared", threads=[t.id]))
    cursor = max(i.rev for i in bus.list_memory(beta))
    bus.forget(None, item.id)  # the observer deletes it

    assert _changes(bus, beta, cursor) == [(item.id, True)]


def test_rewriting_a_deleted_key_replaces_old_grants():
    bus, alpha, beta, gamma = _setup()
    item = bus.remember(alpha, MemoryWrite(key="plan", value=1, visibility="shared", shared_with=["beta"]))
    bus.forget(alpha, item.id)
    again = bus.remember(alpha, MemoryWrite(key="plan", value=2, visibility="shared", shared_with=["gamma"]))

    assert again.id == item.id and again.shared_with == [gamma.id]
    assert [i.id for i in bus.list_memory(gamma)] == [item.id]
    assert not bus.list_memory(beta)
