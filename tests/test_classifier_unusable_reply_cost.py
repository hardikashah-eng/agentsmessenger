"""A classifier reply the planner can't use (a refusal, null content, an unreadable body) still counts toward the spending cap."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.caps import cost_day
from agentsmessenger.classifier import MAX_RESPONSE_BYTES, ClassifierConfig, ClassifierError, HttpClassifier
from agentsmessenger.models import AgentCard
from agentsmessenger.planner import PlanIn, Planner
from agentsmessenger.router import RouterConfig

ASK = "1. Research agent protocol adoption\n2. Draft a short blog intro"
REPORTED = (900 * 2.0 + 40 * 10.0) / 1e6  # the usage the provider reports below, at the prices in cfg()


def cfg(provider="openai"):
    return ClassifierConfig(provider=provider, model="m-1", url="https://llm.example/v1", api_key="k-123",
                            usd_per_mtok_in=2.0, usd_per_mtok_out=10.0, timeout_s=2.0)


def fixed(body: bytes):
    def transport(*_):  # the url, headers, payload and timeout a real transport gets
        return body
    return transport


def as_json(doc) -> bytes:
    return json.dumps(doc).encode()


ANTHROPIC_REFUSAL = as_json({"stop_reason": "refusal", "content": [], "usage": {"input_tokens": 900, "output_tokens": 40}})
OPENAI_REFUSAL = as_json({"choices": [{"message": {"content": None, "refusal": "no"}}],
                          "usage": {"prompt_tokens": 900, "completion_tokens": 40}})
OPENAI_NO_CHOICES = as_json({"error": "upstream hiccup", "usage": {"prompt_tokens": 900, "completion_tokens": 40}})


@pytest.mark.parametrize("provider, body, reason", [
    ("anthropic", ANTHROPIC_REFUSAL, "refused"),
    ("openai", OPENAI_REFUSAL, "bad_response"),
    ("openai", OPENAI_NO_CHOICES, "bad_response"),
], ids=["anthropic-refusal", "openai-refusal", "openai-no-choices"])
def test_unusable_reply_carries_the_usage_the_provider_reported(provider, body, reason):
    with pytest.raises(ClassifierError) as e:
        HttpClassifier(cfg(provider), transport=fixed(body)).classify(ASK, ["research"])
    assert e.value.reason == reason
    assert e.value.cost_usd == pytest.approx(REPORTED)


@pytest.mark.parametrize("provider, body, reason", [
    ("anthropic", as_json({"stop_reason": "refusal", "content": []}), "refused"),
    ("openai", as_json({"choices": [{"message": {"content": None}}], "usage": {"prompt_tokens": True}}), "bad_response"),
    ("openai", b"<html>gateway</html>", "bad_response"),
    ("openai", b"x" * (MAX_RESPONSE_BYTES + 1), "response_too_large"),
], ids=["anthropic-refusal", "bool-usage", "gateway-page", "too-large"])
def test_unusable_reply_without_usage_is_charged_like_a_timeout(provider, body, reason):
    with pytest.raises(ClassifierError) as e:
        HttpClassifier(cfg(provider), transport=fixed(body)).classify(ASK, ["research"])
    assert e.value.reason == reason
    assert e.value.cost_usd > 0  # the request reached the provider, so it may be billed


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.delenv("AMSG_CLASSIFIER", raising=False)
    b = Bus(Store(), router=RouterConfig(verify=False))
    b.register(AgentCard(name="helper", capabilities=["research", "text.write", "general"]))
    return b


def test_planner_counts_a_refusal_toward_the_daily_cap(bus):
    planner = Planner(bus, classifier=HttpClassifier(cfg("anthropic"), transport=fixed(ANTHROPIC_REFUSAL)))
    out = planner.preview(PlanIn(text=ASK))
    assert out["classifier"]["reason"] == "refused"
    assert out["classifier"]["cost_usd"] == pytest.approx(REPORTED)
    assert bus.store.spent_on("classifier", cost_day()) == pytest.approx(REPORTED)
