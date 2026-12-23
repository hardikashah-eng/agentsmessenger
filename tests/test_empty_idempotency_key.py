"""An empty idempotency key means no key: every such message is sent, none fails on the unique index."""

import sqlite3
from contextlib import closing

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent


def _bus():
    bus = Bus(Store(), seed=1)
    alice, _ = bus.register(AgentCard(name="alice", capabilities=["x"]))
    bus.register(AgentCard(name="bob", capabilities=["y"]))
    return bus, alice


def test_two_new_threads_with_an_empty_key_are_both_sent():
    bus, alice = _bus()
    first = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob"), idempotency_key=""))
    second = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob"), idempotency_key=""))
    assert second.seq != first.seq
    assert second.thread_id != first.thread_id
    threads = bus.store.list_threads()
    assert len(threads) == 2
    # No thread is left behind without its opening message.
    assert all(len(bus.store.thread_messages(t.id)) == 1 for t in threads)


def test_posts_into_one_thread_with_an_empty_key_are_both_sent():
    bus, alice = _bus()
    opener = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob")))
    for n in range(2):
        bus.send(alice, EnvelopeIn(intent=Intent.inform, thread_id=opener.thread_id, text=f"note {n}",
                                   idempotency_key=""))
    texts = [m.text for m in bus.store.thread_messages(opener.thread_id)]
    assert texts == [None, "note 0", "note 1"]


def test_a_real_key_still_returns_the_first_message():
    bus, alice = _bus()
    first = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob"), idempotency_key="k1"))
    again = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob"), idempotency_key="k1"))
    assert again.seq == first.seq
    assert len(bus.store.list_threads()) == 1


def test_an_empty_key_stored_before_the_fix_does_not_block_new_messages(tmp_path):
    path = str(tmp_path / "messenger.db")
    bus = Bus(Store(path), seed=1)
    alice, _ = bus.register(AgentCard(name="alice", capabilities=["x"]))
    bus.register(AgentCard(name="bob", capabilities=["y"]))
    first = bus.send(alice, EnvelopeIn(intent=Intent.request, to=Address(agent="bob")))
    # A database written before the fix may already hold "" as one of this sender's keys.
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("UPDATE messages SET idem_key='' WHERE seq=?", (first.seq,))
    later = bus.send(alice, EnvelopeIn(intent=Intent.inform, thread_id=first.thread_id, text="later",
                                       idempotency_key=""))
    assert later.seq > first.seq
    assert [m.text for m in bus.store.thread_messages(first.thread_id)] == [None, "later"]
