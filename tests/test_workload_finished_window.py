"""Finished work stays counted in the workload view when many live threads were updated after it."""

from datetime import timedelta

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, ThreadState, utcnow
from agentsmessenger.workload import Workload

LIVE = 520  # more live threads than the 500 most recently updated threads the view used to read


def _thread(store, creator, owner, state):
    t = store.create_thread(subject=f"{state.value} task", creator=creator, capability=None, budget_usd=None, deadline=None)
    t.owner = owner
    t.state = state
    return store.save_thread(t)


def test_finished_work_is_counted_behind_a_busy_live_backlog():
    store = Store()
    coder, _ = store.register_agent(AgentCard(name="coder", capabilities=["code.task"]))
    busy, _ = store.register_agent(AgentCard(name="busy", capabilities=["code.task"]))
    _thread(store, "user", coder.id, ThreadState.done)
    _thread(store, "user", coder.id, ThreadState.failed)
    for _ in range(LIVE):  # updated after the finished ones, so they lead "most recently updated"
        _thread(store, "user", busy.id, ThreadState.working)

    by = {r["name"]: r for r in Workload(Bus(store)).summary()["agents"]}
    assert by["coder"]["done_24h"] == 1 and by["coder"]["failed_24h"] == 1
    assert by["coder"]["usually"] == "under a minute"
    assert len(by["busy"]["working"]) == LIVE


def test_threads_finished_since_reads_only_finished_work_in_the_window():
    store = Store()
    done = _thread(store, "user", "agt_a", ThreadState.done)
    failed = _thread(store, "user", "agt_a", ThreadState.failed)
    _thread(store, "user", "agt_a", ThreadState.working)
    now = utcnow()
    assert {t.id for t in store.threads_finished_since(now - timedelta(minutes=5))} == {done.id, failed.id}
    assert not store.threads_finished_since(now + timedelta(seconds=1))
    assert len(store.threads_finished_since(now - timedelta(minutes=5), limit=1)) == 1
