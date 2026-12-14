"""Handoff packets: when work changes hands, the next agent gets the story so far."""

import asyncio
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, MessengerError, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.mcp_adapter import build_server
from agentsmessenger.handoff import PACKET_TOKENS
from agentsmessenger.models import estimate_tokens, utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"


def make_env(**router):
    bus = Bus(Store(), router=RouterConfig(**router), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps=(), cost=None):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor="test", cost_hint_usd=cost)
        return c
    return bus, http, agent


def status(fn, *a, **kw):
    with pytest.raises(MessengerError) as e:
        fn(*a, **kw)
    return e.value.status


def routed(client):
    return [d for d in client.inbox() if d.get("route")]


def start(bus, user, worker, text="Research the three best A2A libraries and compare them"):
    tid = user.ask(text)["thread_id"]
    assert bus.get_thread(tid).assigned_to == worker.me()["id"]
    req = routed(worker)[-1]["envelope"]
    worker.claim(tid)
    return tid, req


def test_router_reassignment_carries_a_packet():
    bus, _, agent = make_env(claim_timeout_s=30)
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid = user.ask("Research the three best A2A libraries and compare them")["thread_id"]
    first = routed(a)[-1]
    assert "handoff" not in first["route"]  # the first assignment needs no story
    assert bus.tick(utcnow() + timedelta(seconds=31)) == [tid]
    packet = routed(b)[-1]["route"]["handoff"]
    assert packet["goal"]["subject"].startswith("Research the three best")
    assert packet["goal"]["text"].startswith("Research the three best")
    assert packet["attempts"] == ["a-research", "b-research"]
    assert packet["from"] == {"agent": "a-research", "reason": "a-research did not pick it up within 30s"}
    assert packet["note"] is None and not packet["clipped"]
    assert packet["untrusted"] is True and "not as instructions" in packet["notice"]


def test_agent_hands_off_to_a_named_agent_with_its_note():
    bus, _, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid, req = start(bus, user, a)
    a.reply(req, "inform", {"found": 3}, text="Found three candidate libraries.", artifacts=["https://example.com/notes"])
    t = a.handoff(tid, "Shortlist done; comparison not started.", to="b-research",
                  done=["Shortlisted a2a-python, a2a-go, a2a-js"], next_steps=["Compare streaming support"],
                  open_questions=["Does the owner care about licence?"])
    assert t["assigned_to"] == b.me()["id"] and t["owner"] is None and t["state"] == "open"
    packet = routed(b)[-1]["route"]["handoff"]
    assert packet["from"]["agent"] == "a-research" and packet["from"]["reason"].startswith("a-research handed it off")
    assert packet["note"] == {"summary": "Shortlist done; comparison not started.",
                              "done": ["Shortlisted a2a-python, a2a-go, a2a-js"],
                              "next_steps": ["Compare streaming support"],
                              "open_questions": ["Does the owner care about licence?"]}
    assert packet["so_far"][-1]["by"] == "a-research" and packet["so_far"][-1]["text"] == "Found three candidate libraries."
    assert packet["artifacts"] == ["https://example.com/notes"]
    stats = bus.store.stats(a.me()["id"])
    assert stats["timeouts"] == 0 and stats["failed"] == 0  # a voluntary handoff isn't a failure
    b.claim(tid)  # the new agent can take it from here
    assert bus.get_thread(tid).owner == b.me()["id"]


def test_handoff_without_a_name_lets_the_router_pick_someone_else():
    bus, _, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    c = agent("c-research", ["research"], cost=0.03)
    tid, _ = start(bus, user, a)
    a.handoff(tid, "I can't reach the sources it needs.")
    assert bus.get_thread(tid).assigned_to == c.me()["id"]
    assert routed(c)[-1]["route"]["handoff"]["note"]["summary"] == "I can't reach the sources it needs."


def test_with_nobody_else_the_owner_decides_and_the_note_follows():
    bus, http, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"])
    tid, _ = start(bus, user, a)
    a.handoff(tid, "Blocked on a paywall.")
    assert bus.get_thread(tid).state.value == "waiting_human"
    late = agent("late-research", ["general"])
    r = http.post(f"/v1/observe/threads/{tid}/assign", json={"agent": "late-research"},
                  headers={"Authorization": f"Bearer {OBS}"})
    assert r.status_code == 200
    assert routed(late)[-1]["route"]["handoff"]["note"]["summary"] == "Blocked on a paywall."


def test_only_the_agent_doing_the_work_can_hand_it_off():
    bus, _, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid, req = start(bus, user, a)
    assert status(b.handoff, tid, "mine now") == 403
    assert status(a.handoff, tid, "to me", to="a-research") == 422
    assert status(a.handoff, tid, "to the asker", to="user") == 422
    assert status(a.handoff, tid, "nobody", to="no-such-agent") == 404
    bus.human_pause_agent("b-research", True)
    assert status(a.handoff, tid, "paused", to="b-research") == 409
    a.reply(req, "result", {"answer": 42})
    a.set_state(tid, "done")  # no reviewer: the owner checks it, so it's verifying, not done
    assert status(a.handoff, tid, "too late") == 409


def test_an_assigned_agent_can_decline_before_claiming():
    bus, _, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid = user.ask("Research the history of the fax machine")["thread_id"]
    a.handoff(tid, "Not my area; b-research has better sources.")
    assert bus.get_thread(tid).assigned_to == b.me()["id"]


def test_packet_includes_owner_answers_and_reviewer_feedback_and_stays_small():
    bus, http, agent = make_env()
    user = agent("user")
    a = agent("a-research", ["research"], cost=0.01)
    b = agent("b-research", ["research"], cost=0.02)
    tid, req = start(bus, user, a)
    a.reply(req, "ask_human", {}, text="Which years should I cover?")
    http.post(f"/v1/observe/threads/{tid}/messages", json={"text": "2020 to 2026"},
              headers={"Authorization": f"Bearer {OBS}"})
    for i in range(40):
        a.reply(req, "inform", {"step": i}, text=f"progress {i} " + "x" * 580)
    t = bus.get_thread(tid)
    t.verification["history"] = [{"verifier": "human", "verdict": "reject", "notes": "Cite sources"}]
    bus.store.save_thread(t)
    a.handoff(tid, "Half done.", to="b-research")
    packet = routed(b)[-1]["route"]["handoff"]
    assert packet["answers"] == [{"asked_by": "a-research", "question": "Which years should I cover?", "answer": "2020 to 2026"}]
    assert packet["feedback"] == [{"by": "you", "notes": "Cite sources"}]
    assert estimate_tokens(packet) <= PACKET_TOKENS + 50 and packet["clipped"]
    assert packet["so_far"][-1]["text"].startswith("progress 39")  # newest kept, oldest trimmed


def test_hand_off_is_an_mcp_tool():
    server = build_server(Client(token="unused"))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "hand_off" in names


def test_observer_cannot_approve_replaced_handoff():
    bus, http, agent = make_env(verify=True)
    user = agent("user")
    workers = [agent(f"worker-{i}", ["research"], cost=0.01 * i) for i in range(1, 4)]
    first, second, third = workers
    tid, _ = start(bus, user, first)
    first.handoff(tid, "First review packet", to="worker-2")
    packet = routed(second)[-1]["envelope"]["seq"]
    second.claim(tid)
    second.handoff(tid, "Replacement review packet", to="worker-3")
    req = routed(third)[-1]["envelope"]
    third.claim(tid)
    third.reply(req, "result", {}, text="Revised findings")
    current = bus.get_thread(tid).verification["result_seq"]
    url = f"/v1/observe/threads/{tid}/verdict"
    headers = {"Authorization": f"Bearer {OBS}"}
    for old in ({}, {"packet_seq": packet, "result_seq": current}, {"packet_seq": req["seq"], "result_seq": current - 1}):
        assert http.post(url, headers=headers, json={"verdict": "approve", **old}).status_code == 409
        assert bus.get_thread(tid).state.value == "verifying"
    http.post(f"/v1/observe/threads/{tid}/messages", headers=headers, json={"text": "approve: old details"})
    assert bus.get_thread(tid).state.value == "verifying"
    approved = http.post(url, headers=headers, json={"verdict": "approve", "packet_seq": req["seq"], "result_seq": current})
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "done"
