"""Memory search (`q`) is a literal substring match: % and _ in the query are not SQL wildcards."""

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, MemoryWrite


def make_agent():
    bus = Bus(Store())
    agent, _ = bus.register(AgentCard(name="alpha"))
    return bus, agent


def keys(bus, agent, q):
    return {m.key for m in bus.list_memory(agent, q=q)}


def test_underscore_in_query_is_literal():
    bus, agent = make_agent()
    bus.remember(agent, MemoryWrite(key="user_id", value=1))
    bus.remember(agent, MemoryWrite(key="userXid", value=2))
    assert keys(bus, agent, "user_id") == {"user_id"}
    assert keys(bus, agent, "USER_ID") == {"user_id"}  # still case-insensitive, as before


def test_percent_in_query_is_literal():
    bus, agent = make_agent()
    bus.remember(agent, MemoryWrite(key="half", value=1, summary="rollout at 50% of users"))
    bus.remember(agent, MemoryWrite(key="count", value=2, summary="500 users signed up"))
    assert keys(bus, agent, "50%") == {"half"}
    assert not keys(bus, agent, "%%")  # a bare wildcard no longer lists everything


def test_backslash_in_query_is_literal():
    bus, agent = make_agent()
    bus.remember(agent, MemoryWrite(key="win", value=1, summary="saved under C:\\temp"))
    bus.remember(agent, MemoryWrite(key="other", value=2, summary="saved under C:/temp"))
    assert keys(bus, agent, "C:\\temp") == {"win"}
    assert keys(bus, agent, "temp") == {"win", "other"}
