"""Memory tags are short labels: a long one can't carry content past the value limit into every reader's stubs."""

import json

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.models import (
    MAX_MEMORY_BYTES, AgentCard, EnvelopeIn, Intent, MemoryItem, MemoryWrite, Visibility, utcnow,
)

MAX_TAG_CHARS = 64  # models.MAX_TAG_CHARS; spelled out so the tests run (and fail) on code without it


def two_agents():
    bus = Bus(Store())
    alpha, _ = bus.register(AgentCard(name="alpha", capabilities=["notes.write"]))
    beta, _ = bus.register(AgentCard(name="beta", capabilities=["notes.read"]))
    return bus, alpha, beta


def test_a_tag_longer_than_the_limit_is_refused():
    with pytest.raises(ValidationError) as e:
        MemoryWrite(key="note", value="tiny", tags=["ok", "t" * (MAX_TAG_CHARS + 1)])
    assert e.value.errors()[0]["loc"] == ("tags", 1)


def test_tags_cannot_smuggle_content_past_the_value_limit():
    # Before the fix this write was accepted: a 6-byte value with 1.6 MB of tags, shown in every reader's stubs.
    huge = ["t" * 100_000 + str(i) for i in range(16)]
    assert sum(map(len, huge)) > 20 * MAX_MEMORY_BYTES
    with pytest.raises(ValidationError):
        MemoryWrite(key="note", value="tiny", visibility="public", tags=huge)


def test_full_set_of_tags_at_the_limit_still_works_and_stays_small_for_readers():
    bus, alpha, beta = two_agents()
    tags = [f"{i:02d}" + "x" * (MAX_TAG_CHARS - 2) for i in range(16)]
    item = bus.remember(alpha, MemoryWrite(key="note", value="tiny", visibility="public", tags=tags))
    assert item.tags == sorted(tags)

    stubs = bus.list_memory(beta)
    assert [s.id for s in stubs] == [item.id]
    assert len(json.dumps([s.model_dump(mode="json") for s in stubs])) < 2 * 16 * MAX_TAG_CHARS

    env = bus.send(alpha, EnvelopeIn(intent=Intent.inform, to={"agent": "beta"}, text="see note", memory_refs=[item.id]))
    pack = bus.context_pack(beta, env.thread_id, max_tokens=1500)
    assert pack.tokens_estimate <= 1500
    assert [m.id for m in pack.memory] == [item.id]


def test_items_stored_with_long_tags_before_the_fix_still_load():
    bus, alpha, beta = two_agents()
    now = utcnow()
    old = MemoryItem(id="mem_legacy0001", key="legacy", owner=alpha.id, summary="from an older version",
                     tags=["y" * (MAX_TAG_CHARS * 2)], visibility=Visibility.public, version=1, rev=0, tokens=1,
                     updated_at=now, created_at=now, value="v")
    bus.store.save_memory(old)
    assert [s.key for s in bus.list_memory(beta)] == ["legacy"]
    assert bus.read_memory(beta, old.id).tags == old.tags
