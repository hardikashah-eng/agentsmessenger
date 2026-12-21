"""Delegated tokens: act as an agent in one thread only, on behalf of a named person, until they expire (MSG-15)."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.delegation import MAX_ACTIVE_PER_AGENT, Delegations, DelegationIn, OwnerDelegationIn
from agentsmessenger.guards import Forbidden, GuardError, NotFound
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState, utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app
from agentsmessenger.signing import generate_keypair, sign

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


def make_bus():
    return Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0, mode="instant"))


def add(bus, name, caps_=("code.task",), key=None):
    a, token = bus.register(AgentCard(name=name, capabilities=list(caps_), cost_hint_usd=0.01, vendor="test", public_key=key))
    return a, token


def ask(bus, user, task="add(a, b)", for_whom=None):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": task}, on_behalf_of=for_whom)
    return bus.send(user, env).thread_id


@pytest.fixture
def env():
    bus = make_bus()
    user, _ = add(bus, "user", ())
    coder, _ = add(bus, "coder")
    t1, t2 = ask(bus, user), ask(bus, user, "sub(a, b)")
    bus.claim(coder, t1)
    bus.claim(coder, t2)
    return bus, Delegations(bus), user, coder, t1, t2


def owner_token(dl, bus, agent, tid, **kw):
    body = OwnerDelegationIn(agent=agent.name, thread_id=tid, on_behalf_of=kw.pop("on_behalf_of", "alice@example.com"), **kw)
    return dl.issue(bus.resolve_agent(body.agent), body, "human")


def note(tid=None, intent="inform", **kw):
    """An envelope as a helper would send it; thread_id is left out unless given."""
    env = {"intent": intent, "payload": {"progress": "half done"}, **kw}
    return {**env, "thread_id": tid} if tid else env


def code_of(fn, *a, **kw):
    with pytest.raises(GuardError) as e:
        fn(*a, **kw)
    return e.value.code, e.value.status


# --------------------------------------------------------------- sending

def test_a_delegated_token_sends_as_the_agent_into_its_thread_with_on_behalf_of(env):
    bus, dl, _, coder, t1, _ = env
    issued = owner_token(dl, bus, coder, t1)
    assert issued.token.startswith("amd_") and issued.grant.intents == [Intent.inform, Intent.result, Intent.error]
    sent = dl.send(issued.token, note())
    assert sent.thread_id == t1 and sent.sender == coder.id and sent.on_behalf_of == "alice@example.com"
    row = dl.listing()[0]
    assert row["status"] == "active" and row["uses"] == 1 and row["sent"] == [sent.seq]
    assert issued.token not in str(bus.store.settings_with_prefix("delegation:"))  # stored hashed only


def test_it_cannot_post_into_another_thread_even_one_the_agent_is_in(env):
    bus, dl, _, coder, t1, t2 = env
    token = owner_token(dl, bus, coder, t1).token
    with pytest.raises(Forbidden):
        dl.send(token, note(t2))
    assert all(e.sender != coder.id for e in bus.store.thread_messages(t2))


def test_it_sends_only_its_intents_and_only_for_its_principal(env):
    bus, dl, _, coder, t1, _ = env
    token = owner_token(dl, bus, coder, t1, intents=[Intent.result]).token
    with pytest.raises(Forbidden):
        dl.send(token, note())  # inform isn't on the list
    with pytest.raises(Forbidden):
        dl.send(token, note(intent="result", on_behalf_of="mallory"))
    assert dl.send(token, note(intent="result", on_behalf_of="alice@example.com")).intent == Intent.result
    assert code_of(dl.send, token, note(intent="shout")) == ("invalid_envelope", 422)


def test_it_is_not_an_agent_token(env):
    bus, dl, _, coder, t1, _ = env
    token = owner_token(dl, bus, coder, t1).token
    with pytest.raises(Forbidden):
        bus.authenticate(token)
    assert code_of(dl.send, "am_not_delegated", note()) == ("delegated_token_required", 401)
    assert code_of(dl.send, "amd_unknown", note()) == ("invalid_delegated_token", 401)


def test_the_agents_own_limits_still_apply(env):
    bus, dl, _, coder, t1, _ = env
    token = owner_token(dl, bus, coder, t1).token
    bus.human_pause_agent(coder.name, True)
    assert code_of(dl.send, token, note()) == ("agent_paused", 423)


# ------------------------------------------------------------ ending it

def test_it_expires(env):
    bus, dl, _, coder, t1, _ = env
    t0 = utcnow()
    body = OwnerDelegationIn(agent="coder", thread_id=t1, on_behalf_of="alice", ttl_minutes=5)
    token = dl.issue(coder, body, "human", now=t0).token
    assert dl.read(token, now=t0 + timedelta(minutes=4))
    assert code_of(dl.send, token, note(), now=t0 + timedelta(minutes=5)) == ("delegation_ended", 401)
    assert dl.listing(now=t0 + timedelta(minutes=6))[0]["status"] == "expired"
    assert not dl.listing(now=t0 + timedelta(days=2))  # ended a day ago or more: removed


def test_the_owner_revokes_any_and_an_agent_only_its_own(env):
    bus, dl, _, coder, t1, _ = env
    other, _ = add(bus, "other")
    issued = owner_token(dl, bus, coder, t1)
    with pytest.raises(NotFound):
        dl.revoke(issued.grant.id, other)
    assert dl.revoke(issued.grant.id, coder).revoked_at is not None
    assert code_of(dl.send, issued.token, note()) == ("delegation_ended", 401)
    assert dl.revoke(issued.grant.id).revoked_at is not None  # the owner too; revoking twice is fine
    with pytest.raises(NotFound):
        dl.revoke("dl_nothere")


def test_it_stops_when_the_thread_closes(env):
    bus, dl, _, coder, t1, _ = env
    token = owner_token(dl, bus, coder, t1).token
    dl.send(token, note(intent="result"))
    bus.set_state(coder, t1, ThreadState.done)
    assert code_of(dl.send, token, note()) == ("delegation_ended", 401)
    assert dl.listing()[0]["status"] == "thread_closed"
    assert code_of(owner_token, dl, bus, coder, t1) == ("thread_closed", 409)


# -------------------------------------------------------------- issuing

def test_the_owner_can_delegate_only_for_an_agent_on_the_thread(env):
    bus, dl, _, _, t1, _ = env
    other, _ = add(bus, "other", ("writing",))
    assert code_of(owner_token, dl, bus, other, t1) == ("not_in_thread", 409)
    with pytest.raises(NotFound):
        owner_token(dl, bus, other, "th_missing")


def test_an_agent_delegates_for_itself_or_for_someone_the_thread_already_serves():
    bus = make_bus()
    user, _ = add(bus, "user", ())
    coder, _ = add(bus, "coder")
    tid = ask(bus, user, for_whom="alice@example.com")
    bus.claim(coder, tid)
    dl = Delegations(bus)
    assert dl.issue(coder, DelegationIn(thread_id=tid), coder.id).grant.on_behalf_of == "coder"
    assert dl.issue(coder, DelegationIn(thread_id=tid, on_behalf_of="alice@example.com"), coder.id).grant.issued_by == coder.id
    with pytest.raises(Forbidden):
        dl.issue(coder, DelegationIn(thread_id=tid, on_behalf_of="the-ceo"), coder.id)
    assert [r["agent_name"] for r in dl.listing(coder)] == ["coder", "coder"]
    assert not dl.listing(user)


def test_an_empty_intent_list_and_too_many_tokens_are_refused(env):
    bus, dl, _, coder, t1, _ = env
    assert code_of(owner_token, dl, bus, coder, t1, intents=[]) == ("no_intents", 422)
    for _ in range(MAX_ACTIVE_PER_AGENT):
        owner_token(dl, bus, coder, t1)
    assert code_of(owner_token, dl, bus, coder, t1) == ("too_many_delegations", 429)


# -------------------------------------------------------------- reading

def test_reading_is_scoped_and_can_be_switched_off(env):
    bus, dl, _, coder, t1, _ = env
    reader = owner_token(dl, bus, coder, t1).token
    assert {d.envelope.thread_id for d in dl.read(reader)} == {t1}
    info = dl.describe(reader)
    assert info["grant"]["thread_id"] == t1 and info["thread"]["id"] == t1 and "sent" not in info["grant"]
    writer = owner_token(dl, bus, coder, t1, can_read=False).token
    with pytest.raises(Forbidden):
        dl.read(writer)
    assert set(dl.describe(writer)["thread"]) == {"id", "state"}


# -------------------------------------------------------------- signing

def test_a_signing_agents_envelopes_must_be_complete_and_signed():
    bus = make_bus()
    user, _ = add(bus, "user", ())
    priv, pub = generate_keypair()
    coder, _ = add(bus, "coder", key=pub)
    tid = ask(bus, user)
    bus.claim(coder, tid)
    dl = Delegations(bus)
    token = owner_token(dl, bus, coder, tid).token
    partial = note(tid)
    assert code_of(dl.send, token, {**partial, "signature": sign(partial, priv)}) == ("sign_complete_envelope", 422)
    full = note(tid, on_behalf_of="alice@example.com")
    assert dl.send(token, {**full, "signature": sign(full, priv)}).verified
    assert code_of(dl.send, token, note(tid, on_behalf_of="alice@example.com")) == ("signature_required", 401)


# ------------------------------------------------------------------- HTTP

def test_api_issue_use_and_revoke():
    bus = make_bus()
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    user, _ = add(bus, "user", ())
    coder, coder_token = add(bus, "coder")
    tid = ask(bus, user)
    bus.claim(coder, tid)
    agent_h = {"Authorization": f"Bearer {coder_token}"}
    body = {"agent": "coder", "thread_id": tid, "on_behalf_of": "alice@example.com", "note": "CI job"}

    assert http.post("/v1/observe/delegations", json=body).status_code == 401
    assert http.post("/v1/observe/delegations", json={**body, "ttl_minutes": 2000}, headers=H).status_code == 422
    r = http.post("/v1/observe/delegations", json=body, headers=H)
    assert r.status_code == 201
    token, grant_id = r.json()["token"], r.json()["grant"]["id"]
    dh = {"Authorization": f"Bearer {token}"}

    assert http.get("/v1/delegated", headers=dh).json()["grant"]["on_behalf_of"] == "alice@example.com"
    sent = http.post("/v1/delegated/messages", json={"intent": "inform", "payload": {"step": 1}}, headers=dh)
    assert sent.status_code == 201 and sent.json()["thread_id"] == tid and sent.json()["sender"] == coder.id
    assert http.post("/v1/delegated/messages", json={"intent": "request", "payload": {}}, headers=dh).status_code == 403
    assert http.get("/v1/delegated/messages", headers=dh).status_code == 200
    assert http.post("/v1/messages", json={"thread_id": tid, "intent": "inform"}, headers=dh).status_code == 401
    assert http.get("/v1/me", headers=dh).status_code == 401
    assert http.get("/v1/delegated", headers=agent_h).status_code == 401  # the agent's own token isn't delegated

    mine = http.post("/v1/me/delegations", json={"thread_id": tid}, headers=agent_h)
    assert mine.status_code == 201 and mine.json()["grant"]["on_behalf_of"] == "coder"
    assert len(http.get("/v1/me/delegations", headers=agent_h).json()) == 2
    assert len(http.get("/v1/observe/delegations", headers=H).json()) == 2

    assert http.delete(f"/v1/observe/delegations/{grant_id}", headers=H).json()["revoked_at"]
    assert http.get("/v1/delegated", headers=dh).json()["error"] == "delegation_ended"
    assert http.delete("/v1/me/delegations/dl_nothere", headers=agent_h).status_code == 404
