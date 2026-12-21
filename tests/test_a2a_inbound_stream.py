"""Inbound A2A streaming (message/stream, tasks/resubscribe) and push notifications, on a fake clock and transport."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import asyncio
import json

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import agent_card, inbound_a2a
from agentsmessenger.a2a_inbound import (
    INVALID_PARAMS, NOTIFICATION_TOKEN_HEADER, SIGNATURE_HEADER, InboundLimits, RpcError, check_webhook, jwks,
    verify_push_jwt, WebhookRefused,
)
from agentsmessenger.bus import NotFound
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.router import RouterConfig

HOOK = "https://hooks.example.com/a2a"
ISSUER = "https://messenger.example.test/a2a/worker"
DNS = {"hooks.example.com": ["93.184.216.34"], "internal.example.com": ["10.0.0.5"],
       "metadata.example.com": ["169.254.169.254"]}


class FakeClock:
    """Time moves only when a stream sleeps or a test says so; each sleep can run the next scripted change."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.script: list = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)
        if self.script:
            self.script.pop(0)()


class FakeWebhook:
    """Records POSTs and answers with the next scripted status (an exception means the connection failed)."""

    def __init__(self) -> None:
        self.answers: list = []
        self.posts: list[tuple[str, dict, bytes]] = []

    def __call__(self, url: str, headers: dict, body: bytes) -> int:
        self.posts.append((url, headers, body))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer


class World:
    def __init__(self, **limits) -> None:
        self.bus = Bus(Store(), router=RouterConfig(verify=False))
        self.worker, _ = self.bus.register(AgentCard(name="worker", capabilities=["math"]))
        self.caller, _ = self.bus.register(AgentCard(name="caller"))
        self.other, _ = self.bus.register(AgentCard(name="other"))
        self.clock = FakeClock()
        self.hook = FakeWebhook()
        self.dns = dict(DNS)
        self.hub = inbound_a2a(self.bus, limits=InboundLimits(**limits), clock=self.clock, sleep=self.clock.sleep,
                               post=self.hook, resolve=self.resolve, jitter=lambda: 0.0)
        self.hub.background = False  # tests drive refresh() and deliver_due() on the fake clock

    def resolve(self, host: str, _port: int) -> list[str]:
        if host in self.dns:
            return self.dns[host]
        if host[0].isdigit() or ":" in host:
            return [host]
        raise OSError("no such host")

    def call(self, method: str, params: dict, caller=None, last_event_id=None):
        return asyncio.run(self.hub.handle(1, method, caller or self.caller, self.worker, params, issuer=ISSUER,
                                           last_event_id=last_event_id))

    def send(self, text="add 2 and 3", configuration=None) -> dict:
        params = {"message": {"kind": "message", "role": "user", "messageId": f"m-{text}", "parts": [{"kind": "text", "text": text}]},
                  "configuration": configuration or {}}
        kind, task = self.call("message/send", params)
        assert kind == "result"
        return task

    # Worker-side moves, as the messenger's own agents make them.
    def working(self, tid):
        return lambda: (self.bus.claim(self.worker, tid), self.bus.set_state(self.worker, tid, ThreadState.working))

    def ask_owner(self, tid):
        return lambda: self.bus.set_state(self.worker, tid, ThreadState.waiting_human, "need the owner")

    def resume(self, tid):
        return lambda: self.bus.set_state(self.worker, tid, ThreadState.working)

    def finish(self, tid):
        def move():
            request_seq = self.bus.store.thread_messages(tid, 0, 10)[0].seq
            self.bus.send(self.worker, EnvelopeIn(thread_id=tid, intent=Intent.result, text="5", in_reply_to=request_seq))
            self.bus.set_state(self.worker, tid, ThreadState.done)
        return move

    def fail(self, tid):
        return lambda: self.bus.set_state(self.worker, tid, ThreadState.failed, "could not add")

    def cancel(self, tid):
        def move():
            self.bus.update_blackboard(self.caller, tid, {"a2a_canceled": True})
            self.bus.set_state(self.caller, tid, ThreadState.failed, "canceled via A2A")
        return move


def frames(chunks: list[bytes]) -> list[tuple[str, dict]]:
    out = []
    for chunk in chunks:
        text = chunk.decode()
        if text.startswith(("retry:", ":")):
            continue
        lines = dict(line.split(": ", 1) for line in text.strip().split("\n"))
        body = json.loads(lines["data"])
        assert body["jsonrpc"] == "2.0" and body["id"] == 1 and "result" in body
        out.append((lines["id"], body["result"]))
    return out


def drain(stream, limit: int = 200) -> list[tuple[str, dict]]:
    async def run():
        got = []
        async for chunk in stream:
            got.append(chunk)
            assert len(got) < limit, "stream did not end"
        return got
    return frames(asyncio.run(run()))


def shape(events: list[tuple[str, dict]]) -> list[str]:
    return [r["status"]["state"] if r["kind"] in ("task", "status-update") else f"artifact:{r['artifact']['artifactId']}"
            for _, r in events]


@pytest.fixture
def world():
    return World()


# ------------------------------------------------------------------ streaming

def test_card_advertises_streaming_and_push(world):
    card = agent_card(world.worker, "https://messenger.example.test")
    assert card["capabilities"]["streaming"] is True and card["capabilities"]["pushNotifications"] is True


def test_stream_follows_a_task_through_input_required_and_completion(world):
    params = {"message": {"kind": "message", "role": "user", "messageId": "s1", "parts": [{"kind": "text", "text": "add"}]}}
    kind, stream = world.call("message/stream", params)
    assert kind == "stream"
    tid = world.bus.store.list_threads()[0].id
    world.clock.script = [world.working(tid), world.ask_owner(tid)]
    first = drain(stream)
    assert shape(first) == ["submitted", "working", "input-required"]
    assert first[0][1]["kind"] == "task" and first[0][1]["id"] == tid
    assert [r["kind"] for _, r in first[1:]] == ["status-update", "status-update"]
    assert [r["final"] for _, r in first[1:]] == [False, True]
    assert all(r["taskId"] == tid and r["contextId"] == tid for _, r in first[1:])

    # The owner answers in the messenger; the caller resubscribes from its last event and sees the rest.
    world.clock.script = [world.resume(tid), world.finish(tid)]
    _, again = world.call("tasks/resubscribe", {"id": tid}, last_event_id=first[-1][0])
    rest = drain(again)
    assert [r["kind"] for _, r in rest] == ["status-update", "artifact-update", "status-update"]
    assert shape(rest)[0] == "working" and shape(rest)[2] == "completed"
    assert rest[1][1]["lastChunk"] is True and rest[1][1]["append"] is False
    assert {"kind": "text", "text": "5"} in rest[1][1]["artifact"]["parts"]
    assert rest[-1][1]["final"] is True
    assert world.hub.open_streams() == 0


@pytest.mark.parametrize("end, state", [("fail", "failed"), ("cancel", "canceled")])
def test_stream_ends_on_failed_and_canceled(world, end, state):
    tid = world.send()["id"]
    world.clock.script = [world.working(tid), getattr(world, end)(tid)]
    _, stream = world.call("tasks/resubscribe", {"id": tid})
    got = drain(stream)
    assert shape(got) == ["submitted", "working", state] and got[-1][1]["final"] is True


async def _take(stream, n):
    got = [await anext(stream) for _ in range(n)]
    await stream.aclose()  # the client drops
    return got


def test_resubscribe_after_disconnect_replays_missed_events(world):
    tid = world.send()["id"]
    _, stream = world.call("tasks/resubscribe", {"id": tid})
    seen = frames(asyncio.run(_take(stream, 2)))  # the retry hint, then the snapshot
    assert shape(seen) == ["submitted"] and world.hub.open_streams() == 0

    # While the client is away, something else (the push worker, another stream) keeps watching.
    for move in (world.working(tid), world.ask_owner(tid), world.resume(tid), world.finish(tid)):
        move()
        world.hub.refresh(tid, force=True)

    _, again = world.call("tasks/resubscribe", {"id": tid}, last_event_id=seen[-1][0])
    replay = drain(again)
    assert shape(replay) == ["working", "input-required"]  # a replay ends at the first final event, like the live stream
    _, again = world.call("tasks/resubscribe", {"id": tid}, last_event_id=replay[-1][0])
    tail = drain(again)
    assert [r["kind"] for _, r in tail] == ["status-update", "artifact-update", "status-update"]
    assert shape(tail)[2] == "completed"
    _, done = world.call("tasks/resubscribe", {"id": tid}, last_event_id=tail[-1][0])
    assert not drain(done)  # nothing new on a finished task: the stream closes at once

    # With no id, or one from another server process, the client gets a snapshot instead.
    _, fresh = world.call("tasks/resubscribe", {"id": tid})
    assert shape(drain(fresh)) == ["completed"]
    _, stale = world.call("tasks/resubscribe", {"id": tid}, last_event_id="deadbeef.3")
    assert drain(stale)[0][1]["kind"] == "task"


def test_a_client_that_fell_behind_the_log_gets_a_snapshot():
    w = World(log_events=2)
    tid = w.send()["id"]
    _, stream = w.call("tasks/resubscribe", {"id": tid})
    old = frames(asyncio.run(_take(stream, 2)))
    for move in (w.working(tid), w.ask_owner(tid), w.resume(tid), w.finish(tid)):
        move()
        w.hub.refresh(tid, force=True)
    _, again = w.call("tasks/resubscribe", {"id": tid}, last_event_id=old[-1][0])
    got = drain(again)
    assert got[0][1]["kind"] == "task" and got[0][1]["status"]["state"] == "completed"


def test_stream_refusals(world):
    tid = world.send()["id"]
    world.working(tid)()
    world.finish(tid)()
    finished = {"message": {"kind": "message", "role": "user", "messageId": "late", "taskId": tid,
                            "parts": [{"kind": "text", "text": "one more thing"}]}}
    with pytest.raises(RpcError) as e:
        world.call("message/stream", finished)
    assert e.value.code == -32004
    with pytest.raises(NotFound):
        world.call("tasks/resubscribe", {"id": tid}, caller=world.other)  # not a participant
    with pytest.raises(RpcError) as e:
        world.call("tasks/resubscribe", {})
    assert e.value.code == INVALID_PARAMS


def test_stream_limits_refuse_before_sending():
    w = World(streams_per_caller=1)
    params = {"message": {"kind": "message", "role": "user", "messageId": "a", "parts": [{"kind": "text", "text": "a"}]}}

    async def scenario():
        _, first = await w.hub.handle(1, "message/stream", w.caller, w.worker, params, issuer=ISSUER)
        await anext(first)  # the stream is open and holds the caller's one slot
        threads = len(w.bus.store.list_threads())
        with pytest.raises(RpcError) as e:
            await w.hub.handle(1, "message/stream", w.caller, w.worker, {**params, "message": {**params["message"], "messageId": "b"}},
                               issuer=ISSUER)
        assert e.value.http_status == 429 and len(w.bus.store.list_threads()) == threads  # nothing was sent
        tid = w.bus.store.list_threads()[0].id
        # The worker is another participant with its own slot.
        _, theirs = await w.hub.handle(1, "tasks/resubscribe", w.worker, w.worker, {"id": tid}, issuer=ISSUER)
        await anext(theirs)
        assert w.hub.open_streams(w.caller) == 1 and w.hub.open_streams() == 2
        await first.aclose()
        await theirs.aclose()
        assert w.hub.open_streams() == 0
        _, again = await w.hub.handle(1, "tasks/resubscribe", w.caller, w.worker, {"id": tid}, issuer=ISSUER)
        await anext(again)  # the freed slot can be used again
        assert w.hub.open_streams(w.caller) == 1
        await again.aclose()
    asyncio.run(scenario())


# ------------------------------------------------------------------ push

def test_push_is_delivered_signed_with_the_client_token(world):
    task = world.send(configuration={"pushNotificationConfig": {"url": HOOK, "token": "client-token-1",
                                                                "authentication": {"schemes": ["Bearer"]}}})
    tid = task["id"]
    assert world.hub.pending() == 0  # setting a config sends nothing by itself
    world.working(tid)()
    world.hub.refresh(tid)
    assert world.hub.deliver_due() == 1

    url, headers, body = world.hook.posts[0]
    assert url == HOOK and headers["Content-Type"] == "application/json"
    assert headers[NOTIFICATION_TOKEN_HEADER] == "client-token-1"
    sent = json.loads(body)
    assert sent["kind"] == "task" and sent["id"] == tid and sent["status"]["state"] == "working"
    claims = verify_push_jwt(headers[SIGNATURE_HEADER], body, world.bus.signer.public_key, audience=HOOK, now=world.clock())
    assert claims["taskId"] == tid and claims["iss"] == ISSUER and claims["configId"] == tid
    assert headers["Authorization"] == f"Bearer {headers[SIGNATURE_HEADER]}"  # Bearer with no credentials: our JWT
    assert jwks(world.bus.signer.public_key)["keys"][0]["x"] == world.bus.signer.public_key

    with pytest.raises(ValueError, match="body"):
        verify_push_jwt(headers[SIGNATURE_HEADER], body + b" ", world.bus.signer.public_key, audience=HOOK, now=world.clock())
    with pytest.raises(ValueError, match="another webhook"):
        verify_push_jwt(headers[SIGNATURE_HEADER], body, world.bus.signer.public_key, audience=HOOK + "x", now=world.clock())
    with pytest.raises(ValueError, match="expired"):
        verify_push_jwt(headers[SIGNATURE_HEADER], body, world.bus.signer.public_key, audience=HOOK, now=world.clock() + 3600)

    world.finish(tid)()
    world.hub.refresh(tid)
    world.hub.deliver_due()
    assert [json.loads(b)["status"]["state"] for _, _, b in world.hook.posts] == ["working", "completed"]


def test_push_retries_5xx_with_backoff_and_keeps_order(world):
    tid = world.send()["id"]
    world.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {
        "url": HOOK, "authentication": {"schemes": ["Bearer"], "credentials": "their-api-token"}}})
    world.hook.answers = [503, ConnectionError("reset"), 502, 200, 200]
    world.working(tid)()
    world.hub.refresh(tid)
    world.ask_owner(tid)()
    world.hub.refresh(tid)

    assert world.hub.deliver_due() == 0 and len(world.hook.posts) == 1  # 503: the second waits behind the first
    world.clock.now += 0.5
    assert world.hub.deliver_due() == 0 and len(world.hook.posts) == 1  # not due yet (1 s backoff)
    world.clock.now += 0.5
    world.hub.deliver_due()  # connection failure: 2 s
    world.clock.now += 2
    world.hub.deliver_due()  # 502: 4 s
    world.clock.now += 4
    assert world.hub.deliver_due() == 2
    states = [json.loads(b)["status"]["state"] for _, _, b in world.hook.posts]
    assert states == ["working"] * 4 + ["input-required"]
    assert world.hook.posts[0][1]["Authorization"] == "Bearer their-api-token"
    assert world.hub.stats["retried"] == 3 and world.hub.stats["delivered"] == 2 and world.hub.pending() == 0


def test_push_gives_up_on_4xx_and_after_max_attempts():
    w = World(max_attempts=2)
    tid = w.send(configuration={"pushNotificationConfig": {"url": HOOK}})["id"]
    w.hook.answers = [404, 500, 500]
    w.working(tid)()
    w.hub.refresh(tid)
    w.hub.deliver_due()
    assert w.hub.stats["gave_up"] == 1 and w.hub.pending() == 0  # a 404 is not retried
    w.ask_owner(tid)()
    w.hub.refresh(tid)
    w.hub.deliver_due()
    w.clock.now += 10
    w.hub.deliver_due()
    assert w.hub.stats["gave_up"] == 2 and len(w.hook.posts) == 3 and w.hub.pending() == 0


@pytest.mark.parametrize("url", [
    "http://hooks.example.com/a2a",            # plain http on the internet
    "https://10.0.0.5/hook",                   # private
    "https://127.0.0.1/hook",                  # loopback
    "https://[::1]/hook",
    "https://[::ffff:127.0.0.1]/hook",         # IPv4-mapped loopback
    "https://169.254.169.254/latest/meta-data",  # cloud metadata (link-local)
    "https://100.64.0.1/hook",                 # carrier-grade NAT
    "https://internal.example.com/hook",       # a public name that resolves to a private address
    "https://metadata.example.com/hook",
    "https://user:pw@hooks.example.com/hook",  # credentials in the URL
    "ftp://hooks.example.com/hook",
    "https://nowhere.invalid/hook",            # does not resolve
    "/relative/hook",
])
def test_ssrf_webhook_urls_are_refused(world, url):
    tid = world.send()["id"]
    with pytest.raises(RpcError) as e:
        world.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {"url": url}})
    assert e.value.code == INVALID_PARAMS and "refused" in e.value.message
    with pytest.raises(RpcError):  # message/send with a bad webhook sends nothing
        world.send("another ask", configuration={"pushNotificationConfig": {"url": url}})
    assert len(world.bus.store.list_threads()) == 1


def test_private_webhooks_only_when_allowed_and_never_link_local(world):
    check_webhook("https://10.0.0.5/hook", allow_private=True, resolve=world.resolve)
    check_webhook("http://127.0.0.1:8080/hook", allow_private=True, resolve=world.resolve)
    with pytest.raises(WebhookRefused):
        check_webhook("https://169.254.169.254/", allow_private=True, resolve=world.resolve)
    with pytest.raises(WebhookRefused):
        check_webhook("https://10.0.0.5/hook", allow_private=False, resolve=world.resolve)


def test_webhook_is_checked_again_at_delivery(world):
    tid = world.send(configuration={"pushNotificationConfig": {"url": HOOK}})["id"]
    world.dns["hooks.example.com"] = ["127.0.0.1"]  # DNS now points inside
    world.working(tid)()
    world.hub.refresh(tid)
    world.hub.deliver_due()
    assert not world.hook.posts and world.hub.stats["refused"] == 1


def test_push_config_crud_is_per_caller(world):
    tid = world.send()["id"]
    world.working(tid)()
    cfg = {"id": "mine", "url": HOOK, "token": "t", "authentication": {"schemes": ["Basic"], "credentials": "dXNlcjpwYXNz"}}
    _, saved = world.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": cfg})
    assert saved["taskId"] == tid and saved["pushNotificationConfig"]["id"] == "mine"
    assert "credentials" not in saved["pushNotificationConfig"]["authentication"]  # secrets are not read back
    assert world.call("tasks/pushNotificationConfig/get", {"id": tid})[1] == saved
    assert world.call("tasks/pushNotificationConfig/get", {"id": tid, "pushNotificationConfigId": "mine"})[1] == saved
    assert world.call("tasks/pushNotificationConfig/list", {"id": tid})[1] == [saved]

    # The worker is a participant too, but sees only its own configs.
    assert world.call("tasks/pushNotificationConfig/list", {"id": tid}, caller=world.worker)[1] == []
    with pytest.raises(NotFound):
        world.call("tasks/pushNotificationConfig/list", {"id": tid}, caller=world.other)
    with pytest.raises(RpcError):
        world.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {
            "url": HOOK, "authentication": {"schemes": ["Digest"]}}})

    world.ask_owner(tid)()
    world.hub.refresh(tid)
    world.hub.deliver_due()
    assert world.hook.posts[0][1]["Authorization"] == "Basic dXNlcjpwYXNz"

    assert world.call("tasks/pushNotificationConfig/delete", {"id": tid, "pushNotificationConfigId": "mine"})[1] is None
    assert world.call("tasks/pushNotificationConfig/list", {"id": tid})[1] == []
    with pytest.raises(RpcError):
        world.call("tasks/pushNotificationConfig/get", {"id": tid})
    with pytest.raises(RpcError):
        world.call("tasks/pushNotificationConfig/delete", {"id": tid, "pushNotificationConfigId": "mine"})


def test_push_limits():
    w = World(configs_per_task=1, queue_per_config=2, push_body_bytes=200)
    tid = w.send(configuration={"pushNotificationConfig": {"id": "one", "url": HOOK}})["id"]
    with pytest.raises(RpcError):
        w.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {"id": "two", "url": HOOK}})
    w.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {"id": "one", "url": HOOK + "/v2"}})
    assert [c["pushNotificationConfig"]["url"] for c in w.call("tasks/pushNotificationConfig/list", {"id": tid})[1]] == [HOOK + "/v2"]

    w.hook.answers = [503] * 10
    for move in (w.working(tid), w.ask_owner(tid), w.resume(tid)):
        move()
        w.hub.refresh(tid)
    assert w.hub.pending() == 2 and w.hub.stats["dropped"] == 1  # a stuck webhook keeps only the newest two

    w.hook.answers = []
    w.clock.now += 1000
    w.hub.deliver_due()
    body = json.loads(w.hook.posts[-1][2])
    assert set(body) <= {"kind", "id", "contextId", "status"}  # over the size cap: just enough to call tasks/get


# ------------------------------------------------------------------ HTTP

def test_http_endpoints_mount_streaming_push_and_jwks():
    # pylint: disable=import-outside-toplevel  # only this test needs the web stack
    from fastapi.testclient import TestClient

    from agentsmessenger import Client
    from agentsmessenger.server import create_app

    bus = Bus(Store(), router=RouterConfig(verify=False))
    app = create_app(bus, observer_token="obs", tick_seconds=0)
    with TestClient(app) as http:
        hub = app.state.a2a_inbound
        hub.background = False
        hook = FakeWebhook()
        hub.post, hub.resolve = hook, lambda host, _port: DNS.get(host) or [host]
        worker = Client(http=http, token="obs")
        worker.register("worker", ["math"])
        caller = Client(http=http, token="obs")
        caller.register("caller", [])

        def rpc(method, params, **headers):
            return http.post("/a2a/worker", headers={"Authorization": f"Bearer {caller.token}", **headers},
                             json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

        assert http.get("/a2a/.well-known/jwks.json").json()["keys"][0]["x"] == bus.signer.public_key
        msg = {"kind": "message", "role": "user", "messageId": "h1", "parts": [{"kind": "text", "text": "add"}]}
        task = rpc("message/send", {"message": msg, "configuration": {"pushNotificationConfig": {"url": HOOK}}}).json()["result"]
        assert rpc("tasks/pushNotificationConfig/list", {"id": task["id"]}).json()["result"][0]["taskId"] == task["id"]
        bad = rpc("tasks/pushNotificationConfig/set", {"taskId": task["id"], "pushNotificationConfig": {"url": "https://127.0.0.1/"}})
        assert bad.json()["error"]["code"] == INVALID_PARAMS

        req = worker.inbox()[0]["envelope"]
        worker.claim(req["thread_id"])
        worker.set_state(req["thread_id"], "working")
        worker.reply(req, "result", {"sum": 5}, text="5")
        worker.set_state(req["thread_id"], "done")

        with http.stream("POST", "/a2a/worker", headers={"Authorization": f"Bearer {caller.token}"},
                         json={"jsonrpc": "2.0", "id": 1, "method": "tasks/resubscribe", "params": {"id": task["id"]}}) as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            body = "".join(r.iter_text())
        events = frames([f"{block}\n\n".encode() for block in body.split("\n\n") if block.strip()])
        assert events[0][1]["kind"] == "task" and events[0][1]["status"]["state"] == "completed"

        hub.refresh(task["id"])
        hub.deliver_due()
        assert json.loads(hook.posts[-1][2])["status"]["state"] == "completed"
        assert rpc("tasks/nope", {}).json()["error"]["code"] == -32601
