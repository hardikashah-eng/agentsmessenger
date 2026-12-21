"""Key rotation and revocation: a leaked signing key is replaced in one step and refused after that."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import argparse

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, MessengerError, Store
from agentsmessenger.guards import GuardError, NotFound
from agentsmessenger.key_rotation import AgentRotateIn, KeyRotation, RevokeKeyIn, RotateKeyIn, revocation, revocations, run_cli
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app
from agentsmessenger.signing import generate_keypair, rotation_statement, sign, sign_statement

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


def make_bus():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    priv, pub = generate_keypair()
    signer, _ = bus.register(AgentCard(name="signer", public_key=pub))
    bus.register(AgentCard(name="beta"))
    return bus, signer, priv


def signed(priv, text="hello"):
    env = EnvelopeIn(intent=Intent.inform, to=Address(agent="beta"), text=text)
    return env.model_copy(update={"signature": sign(env, priv)})


def agent_rotate_body(agent_id, old_priv, old_pub, new_priv, new_pub):
    stmt = rotation_statement(agent_id, old_pub, new_pub)
    return AgentRotateIn(public_key=new_pub, old_signature=sign_statement(stmt, old_priv),
                         new_signature=sign_statement(stmt, new_priv))


# -------------------------------------------------------------- owner rotation

def test_owner_rotation_with_a_server_made_key_revokes_the_old_one():
    bus, signer, old_priv = make_bus()
    old_pub = signer.public_key
    assert bus.send(signer, signed(old_priv)).verified

    out = KeyRotation(bus).rotate("signer", RotateKeyIn(reason="leaked in a CI log"))
    new_priv, new_pub = out["private_key"], out["public_key"]
    assert new_pub != old_pub and out["agent"]["public_key"] == new_pub and "token" not in out
    assert out["revoked"] == {"public_key": old_pub, "agent_id": signer.id, "agent": "signer", "by": "owner",
                              "revoked_at": out["revoked"]["revoked_at"], "replaced_by": new_pub}
    assert revocation(bus.store, old_pub).reason == "leaked in a CI log"

    fresh = bus.resolve_agent("signer")
    assert bus.send(fresh, signed(new_priv)).verified  # the new key works at once
    with pytest.raises(GuardError) as e:  # a request authenticated before the rotation, signed with the old key
        bus.send(signer, signed(old_priv, "late"))
    assert e.value.code == "key_revoked" and e.value.status == 401
    with pytest.raises(GuardError) as e:  # the old key against the current record: it no longer verifies
        bus.send(fresh, signed(old_priv, "stolen"))
    assert e.value.code == "bad_signature"


def test_owner_rotation_with_a_given_key_keeps_the_token_unless_asked():
    bus, _, _ = make_bus()
    pub = generate_keypair()[1]  # the owner keeps the private key; the server never sees it
    keys = KeyRotation(bus)
    out = keys.rotate("signer", RotateKeyIn(public_key=pub))
    assert "private_key" not in out and out["public_key"] == pub
    out = keys.rotate("signer", RotateKeyIn(public_key=generate_keypair()[1], new_token=True))
    assert out["token"].startswith("am_") and bus.authenticate(out["token"]).name == "signer"


def test_rotation_refuses_bad_same_and_revoked_keys():
    bus, signer, _ = make_bus()
    keys = KeyRotation(bus)
    for key, code in (("not-a-key", "bad_key"), (signer.public_key, "same_key")):
        with pytest.raises(GuardError) as e:
            keys.rotate("signer", RotateKeyIn(public_key=key))
        assert e.value.code == code and e.value.status == 422
    old = signer.public_key
    keys.rotate("signer")
    with pytest.raises(GuardError) as e:  # rotating back to the leaked key
        keys.rotate("signer", RotateKeyIn(public_key=old))
    assert e.value.code == "key_revoked" and e.value.status == 422
    with pytest.raises(NotFound):
        keys.rotate("nobody")


def test_a_revoked_key_cannot_be_registered_again_by_any_agent():
    bus, signer, _ = make_bus()
    old = signer.public_key
    KeyRotation(bus).rotate("signer")
    with pytest.raises(GuardError) as e:
        bus.register(AgentCard(name="impostor", public_key=old))
    assert e.value.code == "key_revoked" and e.value.status == 422
    plain, _ = bus.register(AgentCard(name="plain"))
    with pytest.raises(GuardError) as e:  # an agent with no key yet can't take the revoked one either
        bus.update_card(plain, AgentCard(name="plain", public_key=old))
    assert e.value.code == "key_revoked"


def test_rotation_gives_a_keyless_agent_its_first_key():
    bus, _, _ = make_bus()
    out = KeyRotation(bus).rotate("beta")
    assert out["revoked"] is None and bus.resolve_agent("beta").public_key == out["public_key"]
    assert not revocations(bus.store)


# ------------------------------------------------------------ owner revocation

def test_revoke_only_stops_the_agent_until_it_gets_a_new_key():
    bus, signer, priv = make_bus()
    keys = KeyRotation(bus)
    out = keys.revoke("signer", RevokeKeyIn(reason="laptop stolen"))
    assert out["paused"] is True and out["revoked"]["replaced_by"] is None and "reason" not in out["revoked"]
    with pytest.raises(GuardError) as e:
        bus.send(bus.resolve_agent("signer"), signed(priv))
    assert e.value.code == "key_revoked"
    assert keys.revoke("signer")["revoked"]["revoked_at"] == out["revoked"]["revoked_at"]  # asking twice changes nothing

    new = keys.rotate("signer", RotateKeyIn(resume=True))
    assert new["agent"]["paused"] is False
    assert new["revoked"]["replaced_by"] == new["public_key"]  # the earlier revocation now says what replaced it
    assert revocation(bus.store, signer.public_key).reason == "laptop stolen"
    assert bus.send(bus.resolve_agent("signer"), signed(new["private_key"])).verified


def test_revoke_can_leave_the_agent_running_and_needs_a_key():
    bus, _, _ = make_bus()
    keys = KeyRotation(bus)
    assert keys.revoke("signer", RevokeKeyIn(pause=False))["paused"] is False
    with pytest.raises(GuardError) as e:
        keys.revoke("beta")
    assert e.value.code == "no_key" and e.value.status == 409


def test_rotation_does_not_resume_a_paused_agent_by_default():
    bus, _, _ = make_bus()
    keys = KeyRotation(bus)
    keys.revoke("signer")
    assert keys.rotate("signer")["agent"]["paused"] is True


# ------------------------------------------------------------ agent rotation

def test_an_agent_rotates_its_own_key_with_proof_of_both_keys():
    bus, signer, old_priv = make_bus()
    new_priv, new_pub = generate_keypair()
    keys = KeyRotation(bus)
    body = agent_rotate_body(signer.id, old_priv, signer.public_key, new_priv, new_pub)
    out = keys.agent_rotate(signer, body)
    assert out["public_key"] == new_pub and out["revoked"]["by"] == "agent"
    assert bus.send(bus.resolve_agent("signer"), signed(new_priv)).verified
    with pytest.raises(GuardError) as e:  # a replay: the statement names the old key, no longer the current one
        keys.agent_rotate(signer, body)
    assert e.value.code == "bad_signature"


def test_agent_rotation_refuses_missing_proofs():
    bus, signer, old_priv = make_bus()
    keys = KeyRotation(bus)
    new_priv, new_pub = generate_keypair()
    other_priv = generate_keypair()[0]
    stmt = rotation_statement(signer.id, signer.public_key, new_pub)
    cases = [
        AgentRotateIn(public_key=new_pub, old_signature=sign_statement(stmt, other_priv), new_signature=sign_statement(stmt, new_priv)),
        AgentRotateIn(public_key=new_pub, old_signature=sign_statement(stmt, old_priv), new_signature=sign_statement(stmt, other_priv)),
    ]
    for body in cases:
        with pytest.raises(GuardError) as e:
            keys.agent_rotate(signer, body)
        assert e.value.code == "bad_signature" and e.value.status == 401
    beta = bus.resolve_agent("beta")
    with pytest.raises(GuardError) as e:
        keys.agent_rotate(beta, agent_rotate_body(beta.id, old_priv, signer.public_key, new_priv, new_pub))
    assert e.value.code == "no_key"
    assert bus.resolve_agent("signer").public_key == signer.public_key


# ------------------------------------------------------------------------ API

@pytest.fixture
def api():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    http = TestClient(create_app(bus, observer_token=OBS))
    priv, pub = generate_keypair()
    agent = Client(http=http, token=OBS)
    agent.register("signer", [], public_key=pub)
    agent.signing_key = priv
    Client(http=http, token=OBS).register("beta", [])
    return bus, http, agent


def test_api_owner_rotates_and_the_lists_follow(api):
    _, http, agent = api
    old_pub = http.get("/v1/keys").json()["agents"]["signer"]
    owner = Client(http=http, token=OBS)
    out = owner.rotate_key("signer", reason="leaked")
    assert out["private_key"] and out["revoked"]["public_key"] == old_pub

    keys = http.get("/v1/keys").json()
    assert keys["agents"]["signer"] == out["public_key"] and keys["revoked"] == "/v1/keys/revoked"
    public = owner.revoked_keys()
    assert [r["public_key"] for r in public] == [old_pub] and "reason" not in public[0]
    private = http.get("/v1/observe/keys/revoked", headers=H).json()
    assert private[0]["reason"] == "leaked"

    with pytest.raises(MessengerError) as e:  # the agent still signs with the old key
        agent.send("inform", to_agent="beta", text="hi")
    assert e.value.status == 401
    agent.signing_key = out["private_key"]
    assert agent.send("inform", to_agent="beta", text="hi")["verified"] is True


def test_api_revoke_hides_the_key_and_is_owner_only(api):
    _, http, agent = api
    r = http.post("/v1/observe/agents/signer/key/revoke", headers={"Authorization": f"Bearer {agent.token}"})
    assert r.status_code == 401
    assert http.post("/v1/observe/agents/signer/key", headers={"Authorization": f"Bearer {agent.token}"}).status_code == 401
    out = Client(http=http, token=OBS).revoke_key("signer", reason="stolen")
    assert out["paused"] is True
    assert "signer" not in http.get("/v1/keys").json()["agents"]
    with pytest.raises(MessengerError) as e:
        agent.send("inform", to_agent="beta", text="hi")
    assert e.value.status == 401  # key_revoked comes before the pause


def test_api_agent_rotates_its_own_key(api):
    _, http, agent = api
    old_pub = http.get("/v1/keys").json()["agents"]["signer"]
    new_priv, new_pub = generate_keypair()
    out = agent.rotate_own_key(new_priv)
    assert out["public_key"] == new_pub and agent.signing_key == new_priv
    assert agent.send("inform", to_agent="beta", text="hi")["verified"] is True
    first = agent.revoked_keys()[0]
    assert first["public_key"] == old_pub and first["by"] == "agent" and first["replaced_by"] == new_pub
    r = http.post("/v1/me/key", json={"public_key": generate_keypair()[1], "old_signature": "x", "new_signature": "y"},
                  headers={"Authorization": f"Bearer {agent.token}"})
    assert r.status_code == 401


def test_cli_needs_the_observer_token(capsys):
    a = argparse.Namespace(agent="signer", observer_token=None, url="http://127.0.0.1:9", revoke_only=False,
                           keep_running=False, public_key=None, reason="", new_token=False, resume=False)
    assert run_cli(a) == 2
    assert "AMSG_OBSERVER_TOKEN" in capsys.readouterr().err
