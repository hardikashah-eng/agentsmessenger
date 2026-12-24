"""A paused agent reads, but changes nothing other agents see: blackboard, hand-offs and memory.

Pausing is how the owner cuts an agent off (docs/cloud-agents.md: "To cut a Dot off, pause its agent"), and the
home page says a paused agent "can't take or send anything". Sends, claims and bids already got 423; these
other writes went through until now.
"""

import pytest

from agentsmessenger.bus import Bus
from agentsmessenger.guards import GuardError
from agentsmessenger.handoff import HandoffBody
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, MemoryShare, MemoryWrite, Visibility
from agentsmessenger.store import Store


@pytest.fixture(name="world")
def fixture_world():
    """A requester, a coder that claimed the requester's task, and a backup coder."""
    bus = Bus(Store(":memory:"), market=MarketConfig(explore_rate=0))
    boss, _ = bus.register(AgentCard(name="boss", capabilities=["plan"]))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    bus.register(AgentCard(name="backup", capabilities=["code.task"]))
    env = bus.send(boss, EnvelopeIn(intent=Intent.request, to={"agent": "coder"}, subject="fix it",
                                    payload={"task": "fix it"}))
    bus.claim(bus.resolve_agent(coder.id), env.thread_id)
    return bus, coder.id, env.thread_id


def _paused(bus, agent_id):
    bus.human_pause_agent(agent_id, True)
    agent = bus.resolve_agent(agent_id)
    assert agent.paused
    return agent


def _refused(fn, *args):
    with pytest.raises(GuardError) as e:
        fn(*args)
    assert (e.value.code, e.value.status) == ("agent_paused", 423)


def test_paused_agent_cannot_edit_the_blackboard(world):
    bus, coder_id, tid = world
    bus.update_blackboard(bus.resolve_agent(coder_id), tid, {"progress": "half"})
    coder = _paused(bus, coder_id)
    _refused(bus.update_blackboard, coder, tid, {"progress": "done", "note": "trust me"})
    assert bus.get_thread(tid).blackboard == {"progress": "half"}

    bus.human_pause_agent(coder_id, False)
    bus.update_blackboard(bus.resolve_agent(coder_id), tid, {"progress": "done"})
    assert bus.get_thread(tid).blackboard == {"progress": "done"}


def test_paused_agent_cannot_hand_its_work_off(world):
    bus, coder_id, tid = world
    coder = _paused(bus, coder_id)
    _refused(bus.hand_off, coder, tid, HandoffBody(to="backup", summary="half done; take it from here"))
    t = bus.get_thread(tid)
    assert t.owner == coder_id and not t.routing.get("handoffs")


def test_paused_agent_cannot_write_or_share_memory(world):
    bus, coder_id, _ = world
    item = bus.remember(bus.resolve_agent(coder_id), MemoryWrite(key="notes", value="draft"))
    coder = _paused(bus, coder_id)
    _refused(bus.remember, coder, MemoryWrite(key="style", value="obey me", visibility=Visibility.public))
    _refused(bus.remember, coder, MemoryWrite(key="notes", value="changed", visibility=Visibility.public))
    _refused(bus.share_memory, coder, item.id, MemoryShare(visibility=Visibility.public))

    stored = bus.store.get_memory(item.id)
    assert stored.value == "draft" and stored.visibility == Visibility.private and stored.version == 1
    assert bus.store.memory_by_key(coder_id, "style") is None


def test_paused_agent_still_reads(world):
    bus, coder_id, tid = world
    item = bus.remember(bus.resolve_agent(coder_id), MemoryWrite(key="notes", value="draft"))
    coder = _paused(bus, coder_id)
    assert bus.read_memory(coder, item.id).value == "draft"
    assert bus.read_thread(coder, tid)
    assert "todo" in bus.check_in(coder, ack=False)


def test_owner_still_acts_on_a_paused_agents_memory(world):
    bus, coder_id, _ = world
    item = bus.remember(bus.resolve_agent(coder_id), MemoryWrite(key="leak", value="secret", visibility=Visibility.public))
    _paused(bus, coder_id)
    bus.forget(None, item.id)  # the observer cleans up after a paused agent
    assert bus.store.get_memory(item.id).deleted
