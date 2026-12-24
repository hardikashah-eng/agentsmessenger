"""Numeric headers accept ASCII digits only: '²' or a 5,000-digit run is refused cleanly, not a 500.

str.isdigit() is true for superscripts ('²') and other scripts' digits ('١'), and int() refuses the first and
any run longer than Python's 4,300-digit limit. Slack's timestamp header and the A2A Last-Event-ID both went
through isdigit() then int(). Starlette reads header bytes as latin-1, so a raw 0xB2 byte arrives as '²'.
"""

import asyncio

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import inbound_a2a
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.slack import SlackAPI, SlackCards, SlackConfig, signature, verify_request

SECRET = "test_signing_secret_123"
NOW = 1531420618
ODD_DIGITS = ["\u00b2", "1531420618\u00b2", "\u0661\u0665\u0663\u0661", "1" * 5000, "\uff11\uff15"]
ODD_IDS = ["superscript", "trailing-superscript", "arabic-indic", "5000-digits", "fullwidth"]


@pytest.mark.parametrize("timestamp", ODD_DIGITS, ids=ODD_IDS)
def test_slack_refuses_a_timestamp_that_is_not_ascii_digits(timestamp):
    headers = {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature(SECRET, timestamp, b"x")}
    assert verify_request(SECRET, headers, b"x", now=NOW) == "bad_timestamp"


def test_slack_still_accepts_a_plain_timestamp():
    headers = {"X-Slack-Request-Timestamp": str(NOW), "X-Slack-Signature": signature(SECRET, str(NOW), b"x")}
    assert verify_request(SECRET, headers, b"x", now=NOW + 5) is None


def test_slack_click_with_a_superscript_timestamp_is_a_401_not_a_crash():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    config = SlackConfig(bot_token="placeholder-bot-token", signing_secret=SECRET, channel="C0DECISION",
                         approvers={"U0OWNER1": "Owner"})
    cards = SlackCards(bus, config, SlackAPI("placeholder-bot-token", transport=lambda _method, _body: {"ok": True}),
                       min_interval_s=0)
    out = cards.handle(b"payload=%7B%7D", {"X-Slack-Request-Timestamp": "\u00b2", "X-Slack-Signature": "v0=1"}, now=NOW)
    assert (out.status, out.body) == (401, {"error": "bad_timestamp"})


async def _first_frames(stream, n=2):
    got = [await anext(stream) for _ in range(n)]
    await stream.aclose()
    return got


@pytest.mark.parametrize("suffix", ODD_DIGITS, ids=ODD_IDS)
def test_a2a_resubscribe_with_an_odd_event_id_gets_a_snapshot(suffix):
    bus = Bus(Store(), router=RouterConfig(verify=False))
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["math"]))
    caller, _ = bus.register(AgentCard(name="caller"))
    tid = bus.send(caller, EnvelopeIn(intent=Intent.request, to=Address(agent="worker"), text="add 2 and 3")).thread_id
    hub = inbound_a2a(bus, post=lambda _url, _headers, _body: 200, jitter=lambda: 0.0)
    hub.background = False
    kind, stream = asyncio.run(hub.handle(1, "tasks/resubscribe", caller, worker, {"id": tid},
                                          issuer="https://messenger.example.test/a2a/worker",
                                          last_event_id=f"{hub.epoch}.{suffix}"))
    assert kind == "stream"
    frames = b"".join(asyncio.run(_first_frames(stream)))
    assert b'"kind": "task"' in frames or b'"kind":"task"' in frames  # a fresh snapshot, not a replay
