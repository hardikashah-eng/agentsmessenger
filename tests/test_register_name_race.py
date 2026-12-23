"""Two registrations (or renames) racing for one name: the loser gets name_taken, not a database error."""

import sqlite3
import threading

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.models import AgentCard


def _race_lookups(bus: Bus, name: str) -> None:
    """Hold every name lookup for `name` until two callers have made it, so both pass the
    'is the name free?' check before either one inserts. That is the window two concurrent
    HTTP requests can hit, made deterministic."""
    barrier = threading.Barrier(2, timeout=5)
    real_get = bus.store.get_agent

    def get_agent(ref: str):
        found = real_get(ref)
        if ref == name:
            barrier.wait()
        return found

    bus.store.get_agent = get_agent  # type: ignore[method-assign]


def _run_both(calls):
    results: list[object] = [None, None]

    def run(i, fn):
        try:
            results[i] = fn()
        except (GuardError, sqlite3.Error) as e:  # the test inspects which one the loser got
            results[i] = e

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return results


def test_concurrent_register_same_name_gives_name_taken():
    bus = Bus(Store())
    _race_lookups(bus, "coder")
    results = _run_both([lambda: bus.register(AgentCard(name="coder", capabilities=["code.task"])),
                         lambda: bus.register(AgentCard(name="coder", capabilities=["code.review"]))])
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1, results
    assert isinstance(errors[0], GuardError) and errors[0].code == "name_taken" and errors[0].status == 409
    agents = bus.store.list_agents()
    assert [a.name for a in agents] == ["coder"]
    # The losing registration left nothing behind: only the winner's one capability is on file.
    assert len(bus.store.list_agents("code.task")) + len(bus.store.list_agents("code.review")) == 1


def test_concurrent_rename_to_same_name_gives_name_taken():
    bus = Bus(Store())
    a, _ = bus.register(AgentCard(name="alpha"))
    b, _ = bus.register(AgentCard(name="beta"))
    _race_lookups(bus, "gamma")
    results = _run_both([lambda: bus.update_card(a, AgentCard(name="gamma")),
                         lambda: bus.update_card(b, AgentCard(name="gamma"))])
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1, results
    assert isinstance(errors[0], GuardError) and errors[0].code == "name_taken"
    assert sorted(x.name for x in bus.store.list_agents()) in (["alpha", "gamma"], ["beta", "gamma"])


def test_store_insert_with_a_taken_name_is_a_guard_error():
    store = Store()
    store.register_agent(AgentCard(name="coder", capabilities=["code.task"]))
    with pytest.raises(GuardError) as e:
        store.register_agent(AgentCard(name="coder", capabilities=["code.review"]))
    assert e.value.code == "name_taken"
    assert store.list_agents("code.review") == []  # rolled back: the losing card's capability isn't on file
    other, _ = store.register_agent(AgentCard(name="other"))
    with pytest.raises(GuardError) as e:
        store.update_card(other.id, AgentCard(name="coder"))
    assert e.value.code == "name_taken"
    assert store.get_agent(other.id).name == "other"
