"""GET /v1/threads/{id}: any agent sees a thread's state, only its readers see the work in it."""

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
SECRET = {"customer": "Acme", "notes": "contract renewal terms"}


def make_bus(**router):
    bus = Bus(Store(), router=RouterConfig(**{"verify": False, **router}), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    return bus, user


def add(bus, name, caps=("code.task",)):
    a, _ = bus.register(AgentCard(name=name, capabilities=list(caps)))
    return a


def ask(bus, user, **extra):
    env = EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "renew Acme"},
                     text="Renew the Acme contract", **extra)
    return bus.send(user, env).thread_id


def claimed_thread():
    bus, user = make_bus()
    coder = add(bus, "coder")
    tid = ask(bus, user)
    bus.claim(coder, tid)
    bus.update_blackboard(coder, tid, SECRET)
    return bus, user, coder, tid


def test_outsider_sees_state_but_not_the_work():
    bus, user, coder, tid = claimed_thread()
    outsider = add(bus, "writer", ["text.write"])
    t = bus.thread_view(outsider, tid)
    assert (t.id, t.state.value, t.owner, t.creator, t.kind) == (tid, "claimed", coder.id, user.id, "code")
    assert not t.subject and not t.blackboard and not t.routing and not t.verification and not t.market
    assert not t.participants and t.budget_usd is None and not t.spent_usd and not t.message_count


def test_participants_and_observers_see_everything():
    bus, user, coder, tid = claimed_thread()
    for reader in (user, coder, None):
        t = bus.thread_view(reader, tid)
        assert t.blackboard == SECRET and t.subject == "Renew the Acme contract" and t.routing


def test_an_agent_that_may_still_join_reads_it_like_the_context_pack():
    bus, user = make_bus(enabled=False)  # broadcast: any code.task agent may join until someone claims
    first, second = add(bus, "first"), add(bus, "second")
    tid = ask(bus, user)
    assert bus.thread_view(second, tid).subject == "Renew the Acme contract"
    bus.claim(first, tid)
    bus.update_blackboard(first, tid, SECRET)
    assert not bus.thread_view(second, tid).blackboard  # claimed by someone else: no longer a reader


def test_losing_bidders_keep_the_sealed_view_after_the_award():
    bus, user = make_bus()
    cheap, solid = add(bus, "cheap"), add(bus, "solid")
    tid = ask(bus, user, bidding="auction")
    bus.submit_bid(cheap, tid, 0.05, 60)
    bus.submit_bid(solid, tid, 0.01, 60)
    t = bus.get_thread(tid)
    assert t.market["status"] == "awarded" and t.assigned_to == solid.id and cheap.id not in t.participants
    seen = bus.thread_view(cheap, tid)
    assert list(seen.market["bids"]) == [cheap.id] and seen.routing["candidates"]


def test_http_get_thread_hides_the_blackboard_from_outsiders():
    bus = Bus(Store(), router=RouterConfig(verify=False), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    clients = {}
    for name, caps in (("user", []), ("coder", ["code.task"]), ("writer", ["text.write"])):
        clients[name] = Client(http=http, token=OBS)
        clients[name].register(name, caps, vendor="test")
    tid = clients["user"].request("code.task", {"task": "renew Acme"})["thread_id"]
    clients["coder"].claim(tid)
    bus.update_blackboard(bus.store.get_agent(clients["coder"].me()["id"]), tid, SECRET)
    assert clients["coder"].thread(tid)["blackboard"] == SECRET
    seen = clients["writer"].thread(tid)
    assert seen["state"] == "claimed" and not seen["blackboard"] and not seen["subject"]
    full = http.get(f"/v1/threads/{tid}", headers={"Authorization": f"Bearer {OBS}"}).json()
    assert full["blackboard"] == SECRET
