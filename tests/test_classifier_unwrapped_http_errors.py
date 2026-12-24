"""http.client's own errors from the classifier's endpoint end in a ClassifierError, so the planner falls back.

urllib wraps socket errors in URLError, but a reply that isn't HTTP (a bad status line, too many headers) or a body
that breaks off mid-chunk raises http.client.HTTPException, which isn't an OSError. Those used to escape
HttpClassifier.classify, and the owner's request failed instead of falling back to the rule-based split.
"""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import http.client
import socket
import threading

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import cost_day
from agentsmessenger.classifier import ACCOUNT, ClassifierConfig, ClassifierError, HttpClassifier
from agentsmessenger.models import AgentCard
from agentsmessenger.planner import PlanIn, Planner
from agentsmessenger.router import RouterConfig

ASK = "1. Research agent protocol adoption\n2. Draft a short blog intro"


def cfg(url="https://llm.example/v1", provider="openai"):
    return ClassifierConfig(provider=provider, model="m-1", url=url, api_key="k-123",
                            usd_per_mtok_in=2.0, usd_per_mtok_out=10.0, timeout_s=3.0)


def raising(error: Exception):
    def transport(*_):  # the url, headers, payload and timeout a real transport gets
        raise error
    return transport


def one_reply(raw: bytes) -> str:
    """A local endpoint that answers one request with these exact bytes, then hangs up. Returns its URL."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(5)  # the thread ends even if the classifier never connects

    def answer() -> None:
        with server:
            conn, _ = server.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(raw)

    threading.Thread(target=answer, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}/v1"


NOT_HTTP = b"this is not an HTTP status line\r\n\r\n"
BROKEN_CHUNK = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n"
TOO_MANY_HEADERS = b"HTTP/1.1 200 OK\r\n" + b"X-Filler: 1\r\n" * 120 + b"\r\n{}"


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.delenv("AMSG_TIMEZONE", raising=False)
    b = Bus(Store(), router=RouterConfig(verify=False))
    for name, caps in (("res", ["research"]), ("writer", ["text.write"])):
        b.register(AgentCard(name=name, capabilities=caps))
    return b


@pytest.mark.parametrize("error, reason", [
    (http.client.BadStatusLine("garbage"), "unreachable"),
    (http.client.LineTooLong("header line"), "unreachable"),
    (http.client.HTTPException("got more than 100 headers"), "unreachable"),
    (http.client.RemoteDisconnected("Remote end closed connection without response"), "unreachable"),
])
def test_a_reply_that_is_not_http_is_unreachable(error, reason):
    with pytest.raises(ClassifierError) as e:
        HttpClassifier(cfg(), transport=raising(error)).classify(ASK, ["research"])
    assert e.value.reason == reason and e.value.cost_usd == 0.0


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_reply_that_breaks_off_is_a_bad_response_that_still_costs(provider):
    with pytest.raises(ClassifierError) as e:
        HttpClassifier(cfg(provider=provider), transport=raising(http.client.IncompleteRead(b"{\"cho"))).classify(ASK, ["research"])
    assert e.value.reason == "bad_response"
    assert e.value.cost_usd > 0  # the provider answered 200 and started the body: the model ran, like a timeout


@pytest.mark.parametrize("raw, reason", [
    pytest.param(NOT_HTTP, "unreachable", id="not-http"),
    pytest.param(BROKEN_CHUNK, "bad_response", id="broken-chunk"),
    pytest.param(TOO_MANY_HEADERS, "unreachable", id="too-many-headers"),
])
def test_the_standard_library_transport_against_a_real_socket(raw, reason):
    with pytest.raises(ClassifierError) as e:
        HttpClassifier(cfg(one_reply(raw))).classify(ASK, ["research"])
    assert e.value.reason == reason


def test_the_planner_falls_back_to_the_rule_split(bus):
    planner = Planner(bus, classifier=HttpClassifier(cfg(one_reply(NOT_HTTP))))
    out = planner.preview(PlanIn(text=ASK))
    assert out["classifier"]["used"] is False and out["classifier"]["reason"] == "unreachable"
    assert [s["text"] for s in out["steps"]] == ["Research agent protocol adoption", "Draft a short blog intro"]


def test_a_broken_off_reply_counts_toward_the_spending_cap(bus):
    planner = Planner(bus, classifier=HttpClassifier(cfg(one_reply(BROKEN_CHUNK))))
    out = planner.preview(PlanIn(text=ASK))
    assert out["classifier"]["reason"] == "bad_response" and out["classifier"]["cost_usd"] > 0
    assert bus.store.spent_on(ACCOUNT, cost_day()) == pytest.approx(out["classifier"]["cost_usd"])
