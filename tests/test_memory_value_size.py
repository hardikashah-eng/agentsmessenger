"""The 64 KB memory limit counts a value as it is stored: compact JSON in UTF-8, not escaped ASCII JSON."""

import json

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.memory import value_bytes
from agentsmessenger.models import MAX_MEMORY_BYTES, AgentCard, MemoryWrite


def _bus_and_agent():
    bus = Bus(Store())
    alpha, _ = bus.store.register_agent(AgentCard(name="alpha", capabilities=[]))
    return bus, alpha


def _stored_bytes(bus, item_id):
    stored = bus.store.get_memory(item_id)
    return len(json.dumps(stored.value, ensure_ascii=False, separators=(",", ":")).encode())


def test_chinese_text_well_under_the_limit_is_kept():
    bus, alpha = _bus_and_agent()
    notes = "数据分析报告" * 3000  # 18,000 characters: 54,002 bytes as stored, 108,002 escaped
    item = bus.remember(alpha, MemoryWrite(key="notes-zh", value=notes))
    assert bus.read_memory(alpha, item.id).value == notes
    assert _stored_bytes(bus, item.id) < MAX_MEMORY_BYTES


def test_emoji_under_the_limit_is_kept():
    bus, alpha = _bus_and_agent()
    value = {"reactions": "\U0001F642" * 10_000}  # 40,016 bytes as stored, 120,016 escaped
    item = bus.remember(alpha, MemoryWrite(key="reactions", value=value))
    assert bus.read_memory(alpha, item.id).value == value


def test_object_is_measured_without_separator_spaces():
    bus, alpha = _bus_and_agent()
    value = {f"k{i:05d}": i for i in range(4500)}  # compact JSON is under 64 KB; with ", " and ": " it is over
    assert value_bytes(value) <= MAX_MEMORY_BYTES < len(json.dumps(value).encode())
    item = bus.remember(alpha, MemoryWrite(key="table", value=value))
    assert bus.read_memory(alpha, item.id).value == value


def test_over_the_limit_reports_the_stored_size():
    bus, alpha = _bus_and_agent()
    value = "数" * 30_000  # 90,002 bytes as stored
    with pytest.raises(GuardError) as err:
        bus.remember(alpha, MemoryWrite(key="too-big", value=value))
    assert err.value.status == 413
    assert "value is 90002 bytes" in str(err.value)


def test_ascii_limit_is_unchanged():
    bus, alpha = _bus_and_agent()
    exact = "a" * (MAX_MEMORY_BYTES - 2)  # the two quotes make it exactly 64 KB
    assert value_bytes(exact) == MAX_MEMORY_BYTES
    bus.remember(alpha, MemoryWrite(key="exact", value=exact))
    with pytest.raises(GuardError):
        bus.remember(alpha, MemoryWrite(key="one-over", value=exact + "a"))


def test_lone_surrogate_is_counted_not_raised():
    assert value_bytes("\ud800") == 5
