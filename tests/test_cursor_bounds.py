"""Read cursors and limits outside SQLite's 64-bit INTEGER range read as the nearest bound instead of raising."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent

TOO_BIG = 2**63  # one past SQLite's largest INTEGER
HUGE = 10**30
TOO_SMALL = -(2**63) - 1  # one below SQLite's smallest INTEGER


@pytest.fixture
def chat():
    """A bus with one direct message from alice to bob, which starts a thread."""
    bus = Bus(Store())
    alice, _ = bus.register(AgentCard(name="alice"))
    bob, _ = bus.register(AgentCard(name="bob"))
    env = bus.send(alice, EnvelopeIn(intent=Intent.inform, to=Address(agent=bob.id), text="hello"))
    return bus, bob, env


@pytest.mark.parametrize("after", [TOO_BIG, HUGE])
def test_cursor_past_every_seq_reads_an_empty_page(chat, after):
    bus, bob, env = chat
    assert not bus.store.inbox(bob.id, after)
    assert not bus.store.thread_messages(env.thread_id, after)
    assert not list(bus.store.messages_since(after))
    # The bus paths behind /v1/inbox and the thread read.
    assert not bus.inbox(bob, after)
    assert not bus.read_thread(None, env.thread_id, after)


def test_cursor_below_every_seq_reads_from_the_start(chat):
    bus, bob, env = chat
    assert [e.seq for e in bus.store.inbox(bob.id, TOO_SMALL)] == [env.seq]
    assert env.seq in [e.seq for e in bus.store.thread_messages(env.thread_id, TOO_SMALL)]
    assert env.seq in [e.seq for e in bus.store.messages_since(TOO_SMALL)]


def test_limit_past_sqlite_range_reads_everything(chat):
    bus, bob, env = chat
    assert [e.seq for e in bus.store.inbox(bob.id, 0, TOO_BIG)] == [env.seq]
    assert env.seq in [e.seq for e in bus.store.thread_messages(env.thread_id, 0, TOO_BIG)]
    assert env.seq in [e.seq for e in bus.store.messages_since(0, TOO_BIG)]


def test_in_range_cursor_is_unchanged(chat):
    bus, bob, env = chat
    assert [e.seq for e in bus.store.inbox(bob.id, env.seq - 1)] == [env.seq]
    assert not bus.store.inbox(bob.id, env.seq)
    assert not bus.store.inbox(bob.id, 2**63 - 1)
