"""Reviewer quorum: high-stakes tasks close only after two independent reviewers approve the same result."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
AUTH = {"Authorization": f"Bearer {OBS}"}


def make_bus(human_fallback=True):
    bus = Bus(Store(), router=RouterConfig(human_fallback=human_fallback), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    coder = add(bus, "coder", ["code.task"], vendor="openai", cost=0.02)
    return bus, user, coder


def add(bus, name, caps=("code.review", "verify"), vendor="anthropic", owner="", cost=None):
    a, _ = bus.register(AgentCard(name=name, capabilities=list(caps), vendor=vendor, owner=owner, cost_hint_usd=cost))
    return a


def ask(bus, user, budget=None):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"}, budget_usd=budget)
    return bus.send(user, env).thread_id


def submit(bus, coder, tid, code="def add(a, b): return a + b"):
    if bus.get_thread(tid).owner is None:
        bus.claim(coder, tid)
        bus.set_state(coder, tid, ThreadState.working)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, payload={"code": code}))
    return bus.get_thread(tid)


def verdict(bus, reviewer, tid, approve=True, notes="looks right"):
    t = bus.get_thread(tid)
    assert t.verification["verifier"] == reviewer.id
    payload = {"verdict": "approve" if approve else "reject", "notes": notes}
    bus.send(reviewer, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=t.verification["request_seq"], payload=payload))
    return bus.get_thread(tid)


def events(bus, tid):
    return [m.payload.get("event") for m in bus.store.thread_messages(tid, 0, 1000)]


def other(t, *agents):
    """The one agent of these that is now asked to review."""
    return next(a for a in agents if a.id == t.verification["verifier"])


# ---------------------------------------------------------------- default

def test_without_a_quorum_one_approval_closes_the_task():
    bus, user, coder = make_bus()
    rev = add(bus, "rev")
    tid = ask(bus, user)
    submit(bus, coder, tid)
    t = verdict(bus, rev, tid)
    assert t.state == ThreadState.done and "quorum" not in t.verification
    assert bus.quorum_settings() == {"kinds": [], "min_budget_usd": None, "needed": 2}


# ------------------------------------------------------------- two approvals

def test_first_approval_is_held_until_a_second_independent_reviewer_approves():
    bus, user, coder = make_bus()
    rev1, rev2 = add(bus, "rev1"), add(bus, "rev2", vendor="google")
    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    first = other(t, rev1, rev2)
    second = rev2 if first is rev1 else rev1

    t = verdict(bus, first, tid)
    assert t.state == ThreadState.verifying and t.verification["status"] == "pending"
    assert t.verification["verifier"] == second.id  # never the first reviewer again
    q = t.verification["quorum"]
    assert q["state"] == "collecting" and [a["reviewer"] for a in q["approvals"]] == [first.id]
    assert "paid" not in t.routing and bus.store.stats(coder.id)["approved"] == 0
    assert "quorum_progress" in events(bus, tid)
    assert bus.store.reputation(first.id, "code", "reviewer")["tasks"] == 1  # the first reviewer gets its usual credit

    t = verdict(bus, second, tid)
    assert t.state == ThreadState.done and t.verification["status"] == "approved"
    assert t.verification["quorum"]["state"] == "met"
    assert [h["verifier"] for h in t.verification["history"]] == [first.id, second.id]
    assert t.routing["paid"] == 0.02 and bus.store.stats(coder.id)["approved"] == 1
    assert "quorum_met" in events(bus, tid)


def test_a_reviewer_with_the_same_owner_as_the_first_is_not_independent_so_the_owner_decides():
    bus, user, coder = make_bus()
    rev1 = add(bus, "rev1", owner="alice")
    twin = add(bus, "rev1-twin", owner="alice", vendor="google")
    bus.set_quorum_settings(["*"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    first = other(t, rev1, twin)

    t = verdict(bus, first, tid)
    assert t.verification["verifier"] == "human" and t.state == ThreadState.verifying  # no independent agent left
    assert bus.not_independent_of([first.id]) == {rev1.id, twin.id}
    t = bus.human_verdict(tid, "approve")
    assert t.state == ThreadState.done and t.verification["quorum"]["state"] == "decided_by_owner"


def test_a_rejection_by_the_second_reviewer_sends_it_back_and_the_next_result_needs_two_fresh_approvals():
    bus, user, coder = make_bus()
    rev1, rev2 = add(bus, "rev1"), add(bus, "rev2", vendor="google")
    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    first = other(t, rev1, rev2)
    second = rev2 if first is rev1 else rev1
    verdict(bus, first, tid)
    t = verdict(bus, second, tid, approve=False, notes="fails on floats")
    assert t.state == ThreadState.working and t.verification["status"] == "rejected"
    assert t.verification["quorum"]["state"] == "split" and t.verification["quorum"]["rejected_by"] == second.name
    assert bus.store.stats(coder.id)["rejected"] == 1 and "paid" not in t.routing

    t = submit(bus, coder, tid, code="def add(a, b): return float(a) + float(b)")
    reviewer = other(t, rev1, rev2)
    t = verdict(bus, reviewer, tid)
    q = t.verification["quorum"]
    assert t.state == ThreadState.verifying and q["result_seq"] == t.verification["result_seq"]
    assert [a["reviewer"] for a in q["approvals"]] == [reviewer.id]  # the old approval doesn't count for the new result
    t = verdict(bus, other(t, rev1, rev2), tid)
    assert t.state == ThreadState.done


def test_a_second_reviewer_that_times_out_is_replaced_by_another_independent_one():
    bus, user, coder = make_bus()
    rev1 = add(bus, "rev1", owner="alice")
    rev2 = add(bus, "rev2", owner="bob", vendor="google")
    twin = add(bus, "rev1-twin", owner="alice", vendor="mistral")
    rev3 = add(bus, "rev3", owner="carol", vendor="local")
    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    first = other(t, rev1, rev2, twin, rev3)
    t = verdict(bus, first, tid)
    second = other(t, rev1, rev2, twin, rev3)
    assert second.id not in bus.not_independent_of([first.id])

    later = utcnow() + timedelta(seconds=RouterConfig().verify_timeout_s + 1)  # a fake clock: no sleeping
    assert tid in bus.tick(now=later)
    t = bus.get_thread(tid)
    third = other(t, rev1, rev2, twin, rev3)
    assert third.id not in bus.not_independent_of([first.id]) | {second.id}
    t = verdict(bus, third, tid)
    assert t.state == ThreadState.done and [a["reviewer"] for a in t.verification["quorum"]["approvals"]] == [first.id, third.id]


def test_an_inconclusive_first_verdict_goes_to_the_owner_as_before():
    bus, user, coder = make_bus()
    rev1 = add(bus, "rev1")
    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    submit(bus, coder, tid)
    t = bus.get_thread(tid)
    bus.send(rev1, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=t.verification["request_seq"], text="hmm"))
    t = bus.get_thread(tid)
    assert t.verification["quorum"]["state"] == "inconclusive" and t.state == ThreadState.waiting_human


# --------------------------------------------------------- the owner decides

def test_the_owner_can_settle_a_task_while_the_second_review_is_pending():
    bus, user, coder = make_bus()
    rev1, rev2 = add(bus, "rev1"), add(bus, "rev2", vendor="google")
    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    verdict(bus, other(t, rev1, rev2), tid)
    t = bus.human_verdict(tid, "approve", "I checked it")
    assert t.state == ThreadState.done and t.verification["overridden_by_human"]
    assert t.verification["quorum"]["state"] == "decided_by_owner"


def test_quorum_comes_before_owner_signoff():
    bus, user, coder = make_bus()
    rev1, rev2 = add(bus, "rev1"), add(bus, "rev2", vendor="google")
    bus.set_quorum_settings(["code"])
    bus.set_signoff_kinds(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    t = verdict(bus, other(t, rev1, rev2), tid)
    assert "signoff" not in t.verification  # the owner isn't asked until both reviewers agree
    t = verdict(bus, other(t, rev1, rev2), tid)
    assert t.state == ThreadState.verifying and t.verification["signoff"]["state"] == "waiting"
    assert t.verification["quorum"]["state"] == "met"
    t = bus.human_verdict(tid, "approve")
    assert t.state == ThreadState.done and t.verification["quorum"]["state"] == "met"


def test_high_stakes_work_is_never_closed_unreviewed_even_without_human_fallback():
    bus, user, coder = make_bus(human_fallback=False)
    plain = ask(bus, user)
    assert submit(bus, coder, plain).verification["status"] == "skipped"  # unchanged for ordinary work

    bus.set_quorum_settings(["code"])
    tid = ask(bus, user)
    t = submit(bus, coder, tid)
    assert t.state == ThreadState.verifying and t.verification["verifier"] == "human"


# ------------------------------------------------------- choosing which tasks

def test_budget_floor_and_per_task_switch_decide_which_tasks_need_two_approvals():
    bus, user, _ = make_bus()
    bus.set_quorum_settings([], min_budget_usd=5)
    small, big = ask(bus, user, budget=1), ask(bus, user, budget=5)
    assert not bus.needs_quorum(bus.get_thread(small)) and bus.needs_quorum(bus.get_thread(big))
    assert bus.needs_quorum(bus.require_quorum(small, True))
    assert not bus.needs_quorum(bus.require_quorum(big, False))
    assert bus.needs_quorum(bus.require_quorum(big, None))  # back to following the settings
    with pytest.raises(GuardError) as e:
        bus.set_quorum_settings(["payments"])
    assert e.value.code == "bad_kind"
    assert bus.set_quorum_settings([" Code ", "code"])["kinds"] == ["code"]


def test_a_closed_task_cant_be_switched():
    bus, user, coder = make_bus()
    rev = add(bus, "rev")
    tid = ask(bus, user)
    submit(bus, coder, tid)
    verdict(bus, rev, tid)
    with pytest.raises(GuardError) as e:
        bus.require_quorum(tid, True)
    assert e.value.code == "thread_closed"


# ------------------------------------------------------------------- the API

def test_quorum_api_needs_the_observer_and_validates():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    assert http.get("/v1/observe/quorum").status_code == 401
    got = http.get("/v1/observe/quorum", headers=AUTH).json()
    assert got["kinds"] == [] and got["needed"] == 2 and "payment" in got["choices"]
    put = http.put("/v1/observe/quorum", json={"kinds": ["payment"], "min_budget_usd": 10}, headers=AUTH).json()
    assert put["kinds"] == ["payment"] and put["min_budget_usd"] == 10
    assert http.put("/v1/observe/quorum", json={"kinds": ["nope"]}, headers=AUTH).status_code == 422
    assert http.put("/v1/observe/quorum", json={"kinds": [], "min_budget_usd": -1}, headers=AUTH).status_code == 422
    add(bus, "coder", ["code.task"])
    user, _ = bus.register(AgentCard(name="user"))
    tid = ask(bus, user)
    t = http.post(f"/v1/observe/threads/{tid}/quorum", json={"required": True}, headers=AUTH).json()
    assert t["verification"]["quorum_required"] is True
