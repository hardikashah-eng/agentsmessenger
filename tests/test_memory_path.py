"""A malformed list index in a memory `path` is a 404 bad_path, never an unhandled ValueError (a 500)."""

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.models import AgentCard, MemoryWrite

FINDINGS = {"findings": [{"title": "zero"}, {"title": "one"}, {"title": "two"}]}


@pytest.fixture(name="memo")
def memo_fixture():
    bus = Bus(Store())
    owner, _ = bus.register(AgentCard(name="owner"))
    item = bus.remember(owner, MemoryWrite(key="report", value=FINDINGS))
    return bus, owner, item.id


@pytest.mark.parametrize("path", [
    "findings.--1",        # lstrip("-") used to let a doubled sign through
    "findings.-",          # a bare sign
    "findings.\u00b2",     # superscript two: str.isdigit() is True, int() raises
    "findings.\u0663",     # Arabic-Indic three: isdigit() and int() both accept it
    "findings.-\u0663",
    "findings.+1",
    "findings. 1",
    "findings.1_0",
    pytest.param("findings." + "9" * 5000, id="findings.9x5000"),  # past int()'s digit limit
    "findings.3",
    "findings.-4",
])
def test_bad_list_index_is_a_404(memo, path):
    bus, owner, memory_id = memo
    with pytest.raises(GuardError) as e:
        bus.read_memory(owner, memory_id, path)
    assert (e.value.code, e.value.status) == ("bad_path", 404)


@pytest.mark.parametrize(("path", "title"), [
    ("findings.0.title", "zero"),
    ("findings.2.title", "two"),
    ("findings.-1.title", "two"),
    ("findings.-3.title", "zero"),
    ("findings.01.title", "one"),
])
def test_ascii_list_indexes_still_work(memo, path, title):
    bus, owner, memory_id = memo
    assert bus.read_memory(owner, memory_id, path).value == title


def test_dict_keys_that_look_like_indexes_still_match():
    bus = Bus(Store())
    owner, _ = bus.register(AgentCard(name="owner"))
    item = bus.remember(owner, MemoryWrite(key="odd", value={"--1": "dashes", "\u00b2": "squared"}))
    assert bus.read_memory(owner, item.id, "--1").value == "dashes"
    assert bus.read_memory(owner, item.id, "\u00b2").value == "squared"
