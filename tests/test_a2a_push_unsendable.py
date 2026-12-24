"""A push notification whose request can't even be built must not stop the push worker for every other webhook."""

import asyncio
import json
import socket

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import inbound_a2a
from agentsmessenger.a2a_inbound import INVALID_PARAMS, HttpxPoster, InboundLimits, RpcError, WebhookRefused, check_webhook
from agentsmessenger.models import AgentCard, ThreadState
from agentsmessenger.router import RouterConfig

GOOD = "https://good.example.com/hook"
BAD = "https://bad.example.com/hook"
ISSUER = "https://messenger.example.test/a2a/worker"


def _resolve(host: str, _port: int) -> list[str]:
    if host.endswith(".example.com"):
        return ["93.184.216.34"]
    raise OSError("no such host")


class Hooks:
    """Fake transport: a POST to BAD fails the way httpx fails on a request it can't build."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.posts: list[tuple[str, dict, bytes]] = []

    def __call__(self, url: str, headers: dict, body: bytes) -> int:
        if url == BAD:
            raise self.error
        self.posts.append((url, headers, body))
        return 200


class Hub:
    def __init__(self, error: Exception) -> None:
        self.bus = Bus(Store(), router=RouterConfig(verify=False))
        self.worker, _ = self.bus.register(AgentCard(name="worker", capabilities=["math"]))
        self.caller, _ = self.bus.register(AgentCard(name="caller"))
        self.now = 1_800_000_000.0
        self.hooks = Hooks(error)
        self.inbound = inbound_a2a(self.bus, limits=InboundLimits(), clock=lambda: self.now, post=self.hooks,
                                   resolve=_resolve, jitter=lambda: 0.0)
        self.inbound.background = False

    def call(self, method: str, params: dict):
        return asyncio.run(self.inbound.handle(1, method, self.caller, self.worker, params, issuer=ISSUER))

    def send(self, text: str) -> str:
        params = {"message": {"kind": "message", "role": "user", "messageId": f"m-{text}",
                              "parts": [{"kind": "text", "text": text}]}}
        return self.call("message/send", params)[1]["id"]

    def push(self, task_id: str, url: str) -> None:
        self.call("tasks/pushNotificationConfig/set", {"taskId": task_id, "pushNotificationConfig": {"url": url}})

    def start(self, task_id: str) -> None:
        self.bus.claim(self.worker, task_id)
        self.bus.set_state(self.worker, task_id, ThreadState.working)
        self.inbound.refresh(task_id)


@pytest.mark.parametrize("error", [UnicodeEncodeError("ascii", "t\u00f6k", 1, 2, "ordinal not in range(128)"),
                                   ValueError("Invalid non-printable ASCII character in URL")])
def test_a_request_that_cannot_be_built_is_given_up_and_the_rest_still_go(error):
    hub = Hub(error)
    bad, good = hub.send("first ask"), hub.send("second ask")
    hub.push(bad, BAD)  # registered first, so it is tried first
    hub.push(good, GOOD)
    hub.start(bad)
    hub.start(good)

    assert hub.inbound.deliver_due() == 1  # on main the error escaped here and nothing after it was sent
    assert [(url, json.loads(body)["id"]) for url, _, body in hub.hooks.posts] == [(GOOD, good)]
    assert hub.inbound.stats["gave_up"] == 1 and hub.inbound.pending() == 0  # not retried: it would fail the same way


def test_the_background_worker_survives_an_unbuildable_request():
    hub = Hub(UnicodeEncodeError("ascii", "t\u00f6k", 1, 2, "ordinal not in range(128)"))
    bad, good = hub.send("first ask"), hub.send("second ask")
    hub.push(bad, BAD)
    hub.push(good, GOOD)
    hub.start(bad)
    hub.start(good)
    hub.bus.set_state(hub.worker, bad, ThreadState.done)
    hub.bus.set_state(hub.worker, good, ThreadState.done)

    async def sleep(_seconds: float) -> None:
        hub.now += 10
        hub.inbound.refresh(bad, force=True)
        hub.inbound.refresh(good, force=True)

    hub.inbound.sleep = sleep
    asyncio.run(asyncio.wait_for(hub.inbound._run(), 5))  # pylint: disable=protected-access  # drive the worker loop directly
    states = [json.loads(body)["status"]["state"] for url, _, body in hub.hooks.posts if url == GOOD]
    assert states == ["working", "completed"]


@pytest.mark.parametrize("field, value", [
    ("token", "t\u00f6ken"),                        # not ASCII: httpx can't encode it as a header
    ("token", "line\r\nX-Injected: 1"),           # a line break
    ("token", "tab\tinside"),
    ("credentials", "p\u00e4ss"),
    ("credentials", "abc\ndef"),
])
def test_push_secrets_that_cannot_be_sent_as_a_header_are_refused(field, value):
    hub = Hub(ValueError("unused"))
    tid = hub.send("an ask")
    cfg: dict = {"url": GOOD}
    if field == "token":
        cfg["token"] = value
    else:
        cfg["authentication"] = {"schemes": ["Bearer"], "credentials": value}
    with pytest.raises(RpcError) as e:
        hub.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": cfg})
    assert e.value.code == INVALID_PARAMS and field in e.value.message
    assert not hub.inbound.push_list(hub.caller, {"id": tid})


def test_printable_ascii_secrets_are_still_accepted():
    hub = Hub(ValueError("unused"))
    tid = hub.send("an ask")
    hub.call("tasks/pushNotificationConfig/set", {"taskId": tid, "pushNotificationConfig": {
        "url": GOOD, "token": "Abc-123 ~!@#$%^&*()_+={}[]|:;'<>,.?/",
        "authentication": {"schemes": ["Basic"], "credentials": "dXNlcjpwYXNz"}}})
    assert len(hub.inbound.push_list(hub.caller, {"id": tid})) == 1


@pytest.mark.parametrize("url", ["https://good.example.com/a\x00b", "https://good.example.com/a\x7fb",
                                 "https://good.example.com/a b\x1f"])
def test_webhook_urls_with_control_characters_are_refused(url):
    with pytest.raises(WebhookRefused):
        check_webhook(url, allow_private=False, resolve=_resolve)


def test_webhook_urls_with_non_ascii_text_are_still_allowed():
    check_webhook("https://good.example.com/caf\u00e9 menu", allow_private=False, resolve=_resolve)  # httpx encodes these


def test_httpx_poster_reports_an_invalid_url_as_a_value_error():
    with socket.socket() as listener:  # a local address that is never actually reached
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        with pytest.raises(ValueError):
            HttpxPoster(timeout=1)(f"http://127.0.0.1:{port}/a\x00b", {}, b"{}")
