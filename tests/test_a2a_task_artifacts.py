"""A2A tasks: a reviewer's verdict judges the work; it is never one of the task's artifacts."""

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import task_outcome, thread_to_task
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig


def _env(verify=True):
    bus = Bus(Store(), router=RouterConfig(verify=verify), market=MarketConfig(explore_rate=0))
    caller, _ = bus.register(AgentCard(name="caller", vendor="acme"))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["math.add"], vendor="openai"))
    reviewer, _ = bus.register(AgentCard(name="rev", capabilities=["verify"], vendor="anthropic"))
    req = bus.send(caller, EnvelopeIn(to=Address(agent="worker"), intent=Intent.request, payload={"a": 2, "b": 3},
                                      text="add these"))
    bus.claim(worker, req.thread_id)
    bus.set_state(worker, req.thread_id, ThreadState.working)
    return bus, worker, reviewer, req


def _result(bus, worker, req, total):
    return bus.send(worker, EnvelopeIn(thread_id=req.thread_id, intent=Intent.result, payload={"sum": total},
                                       text=str(total), in_reply_to=req.seq))


def _verdict(bus, reviewer, tid, approve):
    t = bus.get_thread(tid)
    assert t.verification["verifier"] == reviewer.id
    word = "approve" if approve else "reject"
    return bus.send(reviewer, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=t.verification["request_seq"],
                                         payload={"verdict": word, "notes": "checked", "issues": []},
                                         text=("Approved" if approve else "Rejected") + ": checked"))


def test_approved_task_artifacts_hold_the_work_not_the_verdict():
    bus, worker, reviewer, req = _env()
    work = _result(bus, worker, req, 5)
    verdict = _verdict(bus, reviewer, req.thread_id, approve=True)
    task = thread_to_task(bus, bus.get_thread(req.thread_id))
    assert task["status"]["state"] == "completed"
    assert [a["artifactId"] for a in task["artifacts"]] == [f"seq-{work.seq}"]
    # The verdict is still part of the conversation, just not an output.
    assert str(verdict.seq) in [m["messageId"] for m in task["history"]]
    # A remote caller (like A2AProxy) merges every artifact into its answer: it must get the sum alone.
    assert task_outcome(task) == ("completed", {"sum": 5}, "5")


def test_rejected_then_approved_task_leaves_out_both_verdicts():
    bus, worker, reviewer, req = _env()
    first = _result(bus, worker, req, 6)
    rejected = _verdict(bus, reviewer, req.thread_id, approve=False)
    assert bus.get_thread(req.thread_id).state == ThreadState.working
    second = _result(bus, worker, req, 5)
    approved = _verdict(bus, reviewer, req.thread_id, approve=True)
    ids = [a["artifactId"] for a in thread_to_task(bus, bus.get_thread(req.thread_id))["artifacts"]]
    assert f"seq-{rejected.seq}" not in ids and f"seq-{approved.seq}" not in ids
    assert ids == [f"seq-{first.seq}", f"seq-{second.seq}"]


def test_without_review_every_result_is_an_artifact():
    bus, worker, _, req = _env(verify=False)
    one, two = _result(bus, worker, req, 5), _result(bus, worker, req, 7)
    task = thread_to_task(bus, bus.get_thread(req.thread_id))
    assert [a["artifactId"] for a in task["artifacts"]] == [f"seq-{one.seq}", f"seq-{two.seq}"]
