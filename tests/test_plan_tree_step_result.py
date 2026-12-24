"""The plan tree shows a finished step's own result: never a reviewer's verdict, and the newest one in a long thread."""

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardConfig
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.plan_tree import plan_tree
from agentsmessenger.planner import PlanIn, Planner
from agentsmessenger.router import RouterConfig

ALL = ["research", "text.write", "summarize", "data", "general"]


def start(bus):
    helper, _ = bus.register(AgentCard(name="helper", capabilities=ALL))
    planner = Planner(bus)
    pid = planner.start(PlanIn(text="Plan the launch", steps=["Research the market", "Draft three tweets"]))["thread_id"]
    return helper, planner, pid, planner.view(pid)["steps"][0]["thread_id"]


def review_request(bus, thread_id):
    t = bus.get_thread(thread_id)
    return next(int(seq) for seq, m in t.routing["messages"].items() if m.get("kind") == "verification")


def test_a_reviewers_approval_is_not_shown_as_the_steps_result():
    bus = Bus(Store(), router=RouterConfig(verify=True))
    helper, planner, pid, step = start(bus)
    checker, _ = bus.register(AgentCard(name="checker", capabilities=["review"]))  # after the plan, so the steps go to helper
    bus.claim(helper, step)
    bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.result, text="Market is 40M users."))
    bus.set_state(helper, step, ThreadState.done)
    assert bus.get_thread(step).verification["verifier"] == checker.id
    bus.send(checker, EnvelopeIn(thread_id=step, intent=Intent.result, in_reply_to=review_request(bus, step),
                                 text="Approved: numbers check out", payload={"verdict": "approve", "notes": "numbers check out"}))
    assert bus.get_thread(step).state == ThreadState.done

    one = plan_tree(bus, pid)["steps"][0]  # finished; the planner hasn't collected it yet
    assert one["status"] == "done" and one["note"] == "Market is 40M users."
    planner.tick()
    assert plan_tree(bus, pid)["steps"][0]["note"] == "Market is 40M users."  # the same once the planner records it


def test_a_paused_plan_shows_the_newest_result_of_a_long_step_thread():
    guards = GuardConfig(max_messages_per_thread=2000, max_messages_per_agent_per_minute=10_000)
    bus = Bus(Store(), router=RouterConfig(verify=False), guard_config=guards)
    helper, planner, pid, step = start(bus)
    bus.human_pause_thread(pid, True)  # the planner leaves a paused plan alone, so the tree reads the step thread itself
    bus.claim(helper, step)
    bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.result, text="First draft."))
    for i in range(520):
        bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.inform, text=f"progress {i}", payload={"i": i}))
    bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.result, text="Final answer."))
    bus.set_state(helper, step, ThreadState.done)
    planner.tick()

    one = plan_tree(bus, pid)["steps"][0]
    assert one["status"] == "done" and one["note"] == "Final answer."


def test_a_result_with_only_a_payload_is_shown_as_the_planner_records_it():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    helper, _, pid, step = start(bus)
    bus.claim(helper, step)
    bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.result, text="An early guess."))
    bus.send(helper, EnvelopeIn(thread_id=step, intent=Intent.result, payload={"answer": "40M users", "sources": 3}))
    bus.set_state(helper, step, ThreadState.done)

    assert plan_tree(bus, pid)["steps"][0]["note"] == "40M users"
