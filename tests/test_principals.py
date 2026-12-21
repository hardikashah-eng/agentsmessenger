"""on_behalf_of on an agent's own sends: backed claims go through; others are listed (audit) or refused (enforce)."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.guards import Forbidden, GuardError
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.principals import (
    AUDIT_KEEP, ENV_MODE, PolicyIn, for_agent, grant_in_thread, overview, policy, set_agent_principals, set_policy,
)
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app
from agentsmessenger.signing import generate_keypair, sign

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


@pytest.fixture(autouse=True)
def no_env_mode(monkeypatch):
    monkeypatch.delenv(ENV_MODE, raising=False)


def make_bus(mode=None):
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"))
    if mode:
        set_policy(bus.store, PolicyIn(mode=mode))
    return bus


def add(bus, name, caps_=("code.task",), owner="", key=None):
    a, _ = bus.register(AgentCard(name=name, capabilities=list(caps_), owner=owner, cost_hint_usd=0.01, vendor="test",
                                  public_key=key))
    return a


def ask(bus, sender, for_whom=None):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add(a, b)"},
                     on_behalf_of=for_whom)
    return bus.send(sender, env).thread_id


def reply(bus, agent, tid, for_whom, intent=Intent.inform):
    return bus.send(agent, EnvelopeIn(thread_id=tid, intent=intent, payload={"note": "x"}, on_behalf_of=for_whom))


def refused(fn, *a):
    with pytest.raises(GuardError) as e:
        fn(*a)
    return e.value.code, e.value.status


@pytest.fixture
def team():
    bus = make_bus("enforce")
    user = add(bus, "user", (), owner="dana@example.com")
    coder = add(bus, "coder")
    return bus, user, coder


# --------------------------------------------------------------- the rules

def test_an_agent_may_act_for_itself_its_owner_and_people_listed_for_it(team):
    bus, user, _ = team
    assert ask(bus, user)  # no claim: nothing to check
    assert ask(bus, user, "user") and ask(bus, user, user.id)
    assert ask(bus, user, " Dana@Example.com ")  # its card's owner, compared without case or spaces
    assert refused(ask, bus, user, "cfo@example.com") == ("on_behalf_of_not_allowed", 403)
    set_agent_principals(bus.store, user.id, ["cfo@example.com"])
    assert ask(bus, user, "cfo@example.com")
    assert refused(ask, bus, user, "system") == ("on_behalf_of_not_allowed", 403)


def test_a_refused_send_stores_nothing_and_is_listed_for_the_owner(team):
    bus, user, coder = team
    tid = ask(bus, user, "dana@example.com")
    bus.claim(coder, tid)
    before = bus.get_thread(tid).message_count
    assert refused(reply, bus, coder, tid, "mallory") == ("on_behalf_of_not_allowed", 403)
    assert bus.get_thread(tid).message_count == before
    row = overview(bus)["unbacked_claims"][0]
    assert row["agent"] == "coder" and row["on_behalf_of"] == "mallory" and row["thread_id"] == tid


def test_in_a_thread_the_worker_may_act_for_whoever_the_thread_is_for(team):
    bus, user, coder = team
    set_agent_principals(bus.store, user.id, ["alice@example.com"])  # the owner lets the requester act for alice
    tid = ask(bus, user, "alice@example.com")
    bus.claim(coder, tid)
    assert reply(bus, coder, tid, "ALICE@example.com", Intent.result).on_behalf_of == "ALICE@example.com"  # stored as sent
    assert reply(bus, coder, tid, "dana@example.com")  # the creator's owner
    assert reply(bus, coder, tid, "user")  # an agent taking part
    assert refused(reply, bus, coder, tid, "human") == ("on_behalf_of_not_allowed", 403)  # the owner hasn't written here
    other = ask(bus, user)
    bus.claim(coder, other)
    assert refused(reply, bus, coder, other, "alice@example.com")[0] == "on_behalf_of_not_allowed"  # not carried across


def test_the_owners_own_request_is_for_human_and_whoever_it_names(team):
    bus, _, coder = team
    tid = bus.send(None, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "t"},
                                    on_behalf_of="erin")).thread_id  # the owner's sends aren't checked
    bus.claim(coder, tid)
    assert reply(bus, coder, tid, "human") and reply(bus, coder, tid, "erin")


def test_a_grant_counts_in_one_thread_for_one_agent(team):
    bus, user, coder = team
    t1, t2 = ask(bus, user), ask(bus, user)
    bus.claim(coder, t1)
    bus.claim(coder, t2)
    grant_in_thread(bus.store, t1, coder.id, "frank")
    grant_in_thread(bus.store, t1, coder.id, "Frank ")  # no duplicate
    assert refused(reply, bus, user, t1, "frank")[0] == "on_behalf_of_not_allowed"  # another agent
    assert refused(reply, bus, coder, t2, "frank")[0] == "on_behalf_of_not_allowed"  # another thread
    assert reply(bus, coder, t1, "frank")
    assert reply(bus, user, t1, "frank")  # once a message in the thread is for frank, the thread is for frank
    assert for_agent(bus, coder, t1)["in_thread"].count("frank") == 1
    outsider = add(bus, "outsider", ())
    with pytest.raises(Forbidden):
        for_agent(bus, outsider, t1)  # not a participant


def test_the_card_owner_can_be_distrusted(team):
    bus, user, _ = team
    set_policy(bus.store, PolicyIn(trust_card_owner=False))
    assert policy(bus.store)["mode"] == "enforce"  # unchanged by a partial update
    assert refused(ask, bus, user, "dana@example.com")[0] == "on_behalf_of_not_allowed"
    assert "dana@example.com" not in for_agent(bus, user)["always"]


def test_a_signed_envelope_is_checked_and_never_edited():
    bus = make_bus("enforce")
    private, public = generate_keypair()
    signer = add(bus, "signer", (), owner="dana", key=public)
    good = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"t": 1}, on_behalf_of="dana")
    add(bus, "coder")
    stored = bus.send(signer, good.model_copy(update={"signature": sign(good, private)}))
    assert stored.verified and stored.on_behalf_of == "dana"
    bad = good.model_copy(update={"on_behalf_of": "mallory"})
    assert refused(bus.send, signer, bad.model_copy(update={"signature": sign(bad, private)})) == ("on_behalf_of_not_allowed", 403)


# ------------------------------------------------------------------ modes

def test_audit_is_the_default_and_lets_every_send_through():
    bus = make_bus()
    user, _ = add(bus, "user", ()), add(bus, "coder")
    assert policy(bus.store) == {"mode": "audit", "mode_source": "default", "trust_card_owner": True}
    assert ask(bus, user, "user") and not overview(bus)["unbacked_claims"]
    assert ask(bus, user, "cfo@example.com")
    assert [r["on_behalf_of"] for r in overview(bus)["unbacked_claims"]] == ["cfo@example.com"]
    for i in range(AUDIT_KEEP + 5):
        ask(bus, user, f"p{i}")
    claims = overview(bus)["unbacked_claims"]
    assert len(claims) == AUDIT_KEEP and claims[0]["on_behalf_of"] == f"p{AUDIT_KEEP + 4}"  # newest first


def test_off_checks_and_lists_nothing():
    bus = make_bus("off")
    user, _ = add(bus, "user", ()), add(bus, "coder")
    assert ask(bus, user, "anyone")
    assert not overview(bus)["unbacked_claims"]


def test_the_environment_sets_the_mode_until_the_owner_picks_one(monkeypatch):
    monkeypatch.setenv(ENV_MODE, "Enforce")
    bus = make_bus()
    user, _ = add(bus, "user", ()), add(bus, "coder")
    assert policy(bus.store)["mode_source"] == "env"
    assert refused(ask, bus, user, "x")[0] == "on_behalf_of_not_allowed"
    set_policy(bus.store, PolicyIn(mode="audit"))
    assert policy(bus.store)["mode_source"] == "setting" and ask(bus, user, "x")
    monkeypatch.setenv(ENV_MODE, "nonsense")
    set_policy(bus.store, PolicyIn(trust_card_owner=True))
    assert policy(bus.store)["mode"] == "audit"  # a stored mode outlives later partial updates


def test_listing_people_cleans_the_list():
    bus = make_bus()
    a = add(bus, "a", ())
    assert set_agent_principals(bus.store, a.id, [" x@example.com", "X@example.com", "y"]) == ["x@example.com", "y"]
    assert overview(bus)["agents"] == {"a": ["x@example.com", "y"]}
    with pytest.raises(GuardError):
        set_agent_principals(bus.store, a.id, ["System"])
    with pytest.raises(GuardError):
        set_agent_principals(bus.store, a.id, ["  "])
    assert not set_agent_principals(bus.store, a.id, [])
    assert not overview(bus)["agents"]


# -------------------------------------------------------------------- API

def test_api_policy_lists_and_refusal():
    bus = make_bus()
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    _, user_token = bus.register(AgentCard(name="user", owner="dana"))
    bus.register(AgentCard(name="coder", capabilities=["code.task"], cost_hint_usd=0.01))  # someone to route the request to
    uh = {"Authorization": f"Bearer {user_token}"}
    assert http.get("/v1/observe/principals").status_code == 401
    assert http.put("/v1/observe/principals", json={"mode": "loud"}, headers=H).status_code == 422
    assert http.put("/v1/observe/principals", json={"mode": "enforce"}, headers=H).json()["mode"] == "enforce"
    assert http.put("/v1/observe/agents/user/principals", json={"principals": ["cfo"]}, headers=H).json()["principals"] == ["cfo"]
    assert http.get("/v1/observe/agents/nobody/principals", headers=H).status_code == 404
    body = {"intent": "request", "to": {"capability": "code.task"}, "payload": {"task": "t"}}
    sent = http.post("/v1/messages", json={**body, "on_behalf_of": "cfo"}, headers=uh)
    assert sent.status_code == 201
    no = http.post("/v1/messages", json={**body, "on_behalf_of": "mallory"}, headers=uh)
    assert no.status_code == 403 and no.json()["error"] == "on_behalf_of_not_allowed"
    mine = http.get("/v1/me/principals", params={"thread_id": sent.json()["thread_id"]}, headers=uh).json()
    assert mine["mode"] == "enforce" and "cfo" in mine["always"] and "dana" in mine["in_thread"]
    assert http.get("/v1/me/principals", headers=H).status_code == 401  # the observer isn't an agent
    assert http.get("/v1/observe/principals", headers=H).json()["unbacked_claims"][0]["on_behalf_of"] == "mallory"
