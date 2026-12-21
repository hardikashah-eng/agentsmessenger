"""Readers on long threads see the latest messages and the whole thread, not only its first page.

Each test builds a thread longer than the old hard limit (500 on the home page, 10,000 elsewhere)
with store.append, puts the message that matters at the end, and checks the reader finds it.
"""

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import thread_to_task
from agentsmessenger.costs import task_cost
from agentsmessenger.home import Home
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.notify import Notifier
from agentsmessenger.router import RouterConfig

LONG = 10_050  # past the 10,000 messages most readers used to stop at


def make_thread(verify=False):
    bus = Bus(Store(), router=RouterConfig(verify=verify))
    worker, _ = bus.register(AgentCard(name="writer", capabilities=["research"]))
    t = bus.store.create_thread(subject="A long job", creator="human", capability="research",
                                budget_usd=None, deadline=None)

    def add(intent, text, sender=worker.id, kind="agent", cost=0.0):
        env = EnvelopeIn(to=Address(capability="research"), thread_id=t.id, intent=intent, text=text, cost_usd=cost)
        return bus.store.append(env, thread_id=t.id, sender=sender, sender_kind=kind)

    return bus, worker, t, add


def fill(add, n, cost=0.0):
    for i in range(n):
        add(Intent.inform, f"progress {i}", cost=cost)


def test_store_pages_cover_the_whole_thread_both_ways():
    bus, _, t, add = make_thread()
    seqs = [add(Intent.inform, str(i)).seq for i in range(1_234)]
    assert [m.seq for m in bus.store.iter_thread(t.id, page=100)] == seqs
    assert [m.seq for m in bus.store.iter_thread_newest_first(t.id, page=100)] == seqs[::-1]
    # A page size that divides the thread exactly still stops after the last row.
    assert len(list(bus.store.iter_thread(t.id, page=617))) == 1_234
    assert len(list(bus.store.iter_thread_newest_first(t.id, page=617))) == 1_234
    assert not list(bus.store.iter_thread("nope"))


def test_notification_shows_the_latest_question():
    bus, _, t, add = make_thread()
    add(Intent.ask_human, "Which years? (early)")
    fill(add, LONG)
    add(Intent.ask_human, "Include licences? (late)")
    t.state = ThreadState.waiting_human
    bus.store.save_thread(t)
    items = Notifier(bus).waiting()
    assert [i["text"] for i in items] == ["Include licences? (late)"]


def test_home_page_shows_the_latest_question_past_500_messages():
    bus, _, t, add = make_thread()
    add(Intent.ask_human, "Which years? (early)")
    fill(add, 600)
    add(Intent.ask_human, "Include licences? (late)")
    t.state = ThreadState.waiting_human
    bus.store.save_thread(t)
    waiting = Home(bus).summary()["waiting_on_you"]
    assert [w["question"] for w in waiting] == ["Include licences? (late)"]


def test_task_cost_counts_every_message():
    bus, worker, t, add = make_thread()
    fill(add, LONG, cost=0.001)
    rows = task_cost(bus.store, bus.get_thread(t.id))["by_agent"]
    assert [(r["agent"], r["messages"]) for r in rows] == [(worker.name, LONG)]
    assert abs(rows[0]["cost_usd"] - LONG * 0.001) < 1e-6


def test_done_reviews_the_latest_result():
    bus, worker, t, add = make_thread(verify=True)
    t.owner, t.state = worker.id, ThreadState.working
    t.participants.append(worker.id)
    bus.store.save_thread(t)
    add(Intent.result, "first draft")
    fill(add, LONG)
    late = add(Intent.result, "final answer")
    bus.set_state(worker, t.id, ThreadState.done)
    assert bus.get_thread(t.id).verification["result_seq"] == late.seq


def test_context_pack_and_a2a_task_see_the_end_of_the_thread():
    bus, _, t, add = make_thread()
    add(Intent.result, "first draft")
    fill(add, LONG)
    add(Intent.result, "final answer")
    add(Intent.ask_human, "Ship it?")
    pack = bus.context_pack(None, t.id, recent=2)
    assert [r.text for r in pack.latest_results][-1] == "final answer"
    assert [d.envelope.text for d in pack.recent] == ["final answer", "Ship it?"]
    task = thread_to_task(bus, bus.get_thread(t.id), history=3)
    assert [h["parts"][0]["text"] for h in task["history"]] == [f"progress {LONG - 1}", "final answer", "Ship it?"]
    assert [a["parts"][0]["text"] for a in task["artifacts"]] == ["first draft", "final answer"]


def test_delivery_check_counts_all_of_the_workers_cost():
    bus, worker, t, add = make_thread()
    fill(add, LONG, cost=0.001)
    row = bus.check_delivery(bus.get_thread(t.id), worker.id, "research")
    assert abs(row["cost_usd"] - LONG * 0.001) < 1e-6
