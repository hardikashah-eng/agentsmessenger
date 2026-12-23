"""A token count too large for SQLite must not stop a job from finishing.

Agents report `tokens_used` on each message, and token estimates on bids and cards, with no upper bound. The
delivery record that compares them is written when a job is approved or marked done; an integer past SQLite's
signed 64 bits made that write raise OverflowError, so the job could never finish and every retry counted
its approval again.
"""

from agentsmessenger import Bus, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig

HUGE = 2 ** 63  # one past SQLite's largest integer


def _job(verify):
    bus = Bus(Store(), router=RouterConfig(verify=verify), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=0.01))
    bus.register(AgentCard(name="reviewer", capabilities=["code.review"]))
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                    payload={"task": "add tests"})).thread_id
    assert bus.get_thread(tid).assigned_to == coder.id
    bus.claim(coder, tid)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": "ok"}, tokens_used=HUGE))
    return bus, coder, tid


def test_store_keeps_an_out_of_range_count_as_unknown():
    store = Store()
    store.record_delivery({"thread_id": "thr_1", "agent_id": "agt_1", "kind": "code", "at": "2026-12-23T00:00:00+00:00",
                           "tokens_est": -HUGE - 1, "tokens_used": HUGE, "eta_s": 60.0, "on_time": 1})
    row = store.deliveries("agt_1")[0]
    assert row["tokens_used"] is None and row["tokens_est"] is None
    assert row["eta_s"] == 60.0 and row["on_time"] == 1


def test_store_keeps_the_largest_sqlite_integer():
    store = Store()
    store.record_delivery({"thread_id": "thr_1", "agent_id": "agt_1", "kind": "code", "at": "2026-12-23T00:00:00+00:00",
                           "tokens_est": HUGE - 1, "tokens_used": 0})
    row = store.deliveries("agt_1")[0]
    assert row["tokens_est"] == HUGE - 1 and row["tokens_used"] == 0


def test_marking_done_finishes_and_counts_the_approval_once():
    bus, coder, tid = _job(verify=False)
    assert bus.set_state(coder, tid, ThreadState.done).state == ThreadState.done
    assert bus.store.stats(coder.id)["approved"] == 1
    assert bus.store.deliveries(coder.id)[0]["tokens_used"] is None
    assert bus.get_thread(tid).routing["actuals"]["tokens_used"] == HUGE  # the thread keeps what was reported


def test_an_approved_review_finishes_the_job():
    bus, coder, tid = _job(verify=True)
    t = bus.get_thread(tid)
    reviewer = bus.store.get_agent(t.verification["verifier"])
    assert t.state == ThreadState.verifying and reviewer.name == "reviewer"
    bus.send(reviewer, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=t.verification["request_seq"],
                                  payload={"verdict": "approve"}))
    assert bus.get_thread(tid).state == ThreadState.done
    assert bus.store.reputation(coder.id, "code")["approved"] == 1
    assert bus.store.deliveries(coder.id)[0]["tokens_used"] is None
