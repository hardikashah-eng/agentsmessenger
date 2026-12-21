"""Handoff packets on long threads: the packet shows the latest work, not the first 500 messages."""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig

UPDATES = 620  # more than the 500 messages a packet reads


def long_thread(with_request_seq=True):
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    worker, _ = bus.register(AgentCard(name="a-research", capabilities=["research"]))
    nxt, _ = bus.register(AgentCard(name="b-research", capabilities=["research"]))
    t = bus.store.create_thread(subject="Compare A2A libraries", creator=user.id, capability="research",
                                budget_usd=None, deadline=None)

    def add(sender, kind, intent, text):
        env = EnvelopeIn(to=Address(capability="research"), thread_id=t.id, intent=intent, text=text)
        return bus.store.append(env, thread_id=t.id, sender=sender, sender_kind=kind)

    request = add(user.id, "agent", Intent.request, "Research the three best A2A libraries and compare them")
    add(worker.id, "agent", Intent.ask_human, "Which years should I cover? (early)")
    add("human", "human", Intent.inform, "2020 to 2026")
    for i in range(UPDATES):
        add(worker.id, "agent", Intent.inform, f"progress {i}")
    add(worker.id, "agent", Intent.ask_human, "Include licences? (late)")
    add("human", "human", Intent.inform, "Yes, list them")
    if with_request_seq:
        t.routing.update({"request_seq": request.seq, "tried": [worker.id]})
        bus.store.save_thread(t)
    return bus, bus.store.get_thread(t.id), nxt


def test_long_thread_packet_shows_the_latest_updates_and_answers():
    bus, t, nxt = long_thread()
    packet = bus.handoff_packet(t, nxt.id)
    assert packet["so_far"][-1]["text"] == f"progress {UPDATES - 1}"
    assert packet["answers"][-1] == {"asked_by": "a-research", "question": "Include licences? (late)", "answer": "Yes, list them"}
    # The original ask is far outside the latest 500 messages and still leads the packet.
    assert packet["goal"]["text"] == "Research the three best A2A libraries and compare them"


def test_long_thread_packet_finds_the_first_request_without_a_request_seq():
    bus, t, nxt = long_thread(with_request_seq=False)
    packet = bus.handoff_packet(t, nxt.id)
    assert packet["goal"]["text"] == "Research the three best A2A libraries and compare them"
    assert packet["so_far"][-1]["text"] == f"progress {UPDATES - 1}"
