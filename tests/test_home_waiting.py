"""The home page lists everything waiting on the owner, not only what is among the threads changed last."""

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardConfig
from agentsmessenger.home import Home
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig

RECENT = 200  # threads the home page reads by last change


def make_bus(*caps):
    bus = Bus(Store(), router=RouterConfig(), guard_config=GuardConfig(max_messages_per_agent_per_minute=100_000))
    user, _ = bus.register(AgentCard(name="user"))
    peer, _ = bus.register(AgentCard(name="peer", capabilities=["chat"]))
    agents = [bus.register(AgentCard(name=name, capabilities=list(c)))[0] for name, c in caps]
    return bus, user, peer, agents


def busy_day(bus, user, n=RECENT):
    """n newer threads, so anything changed before them falls outside the most recent RECENT."""
    for i in range(n):
        bus.send(user, EnvelopeIn(to={"agent": "peer"}, intent=Intent.inform, text=f"note {i}"))


def submit(bus, user, coder):
    req = bus.send(user, EnvelopeIn(to={"capability": "code.task"}, intent=Intent.request, payload={"task": "add(a, b)"}))
    bus.claim(coder, req.thread_id)
    bus.send(coder, EnvelopeIn(thread_id=req.thread_id, intent=Intent.result, in_reply_to=req.seq,
                               payload={"code": "def add(a, b): return a + b"}))
    return req.thread_id


def waiting(bus):
    return Home(bus).summary()["waiting_on_you"]


def test_an_old_question_stays_on_the_home_page():
    bus, user, _, _ = make_bus()
    tid = bus.send(user, EnvelopeIn(to={"agent": "peer"}, intent=Intent.ask_human, text="Which bucket should I use?")).thread_id
    assert bus.get_thread(tid).state.value == "waiting_human"
    busy_day(bus, user)
    rows = waiting(bus)
    assert [r["id"] for r in rows] == [tid]
    assert rows[0]["type"] == "question" and rows[0]["question"] == "Which bucket should I use?"
    # The notifier reads the same threads, so what it reports is what the page lists.
    assert [t.id for t in bus.store.threads_in_states(["waiting_human"])] == [tid]


def test_an_old_result_waiting_for_the_owner_to_check_stays_listed():
    bus, user, _, (coder,) = make_bus(("coder", ["code.task"]))
    tid = submit(bus, user, coder)
    t = bus.get_thread(tid)
    assert t.state.value == "verifying" and t.verification["verifier"] == "human"
    busy_day(bus, user)
    rows = waiting(bus)
    assert [(r["id"], r["type"]) for r in rows] == [(tid, "approve")]
    assert "def add" in rows[0]["result"]


def test_newest_first_without_duplicates_and_agent_reviews_stay_out():
    bus, user, _, (coder, _rev) = make_bus(("coder", ["code.task"]), ("rev", ["code.review", "verify"]))
    reviewed = submit(bus, user, coder)
    assert bus.get_thread(reviewed).verification["verifier"] != "human"  # an agent checks it, not the owner
    old = bus.send(user, EnvelopeIn(to={"agent": "peer"}, intent=Intent.ask_human, text="old question")).thread_id
    busy_day(bus, user)
    new = bus.send(user, EnvelopeIn(to={"agent": "peer"}, intent=Intent.ask_human, text="new question")).thread_id
    home = Home(bus).summary()
    assert [r["id"] for r in home["waiting_on_you"]] == [new, old]
    assert reviewed not in {r["id"] for r in home["waiting_on_you"] + home["in_progress"]}
