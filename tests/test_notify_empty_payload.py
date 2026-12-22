"""A waiting item with no text and an empty payload must not show the agent's words as "{}"."""

from datetime import datetime, timezone

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent
from agentsmessenger.notify import Notifier, NotifyPrefs


def _waiting_question(payload):
    """A task the writer claims, then asks the owner about with no text and the given payload."""
    bus = Bus(Store())
    writer, _ = bus.register(AgentCard(name="writer", capabilities=["text.write"]))
    req = bus.send(None, EnvelopeIn(intent=Intent.request, subject="launch email", text="Write it", payload={"task": "x"}))
    bus.claim(writer, req.thread_id)
    bus.send(writer, EnvelopeIn(intent=Intent.ask_human, thread_id=req.thread_id, payload=payload))
    n = Notifier(bus, clock=lambda: datetime.now(timezone.utc))
    n.save_prefs(NotifyPrefs(enabled=True, email="owner@example.com", push=False, batch_s=60))
    return n


def test_empty_payload_is_not_shown_as_braces():
    n = _waiting_question({})
    items = n.waiting()
    assert [i["type"] for i in items] == ["question"]
    assert items[0]["text"] == ""
    digest = n.digest(items, [], len(items), datetime.now(timezone.utc))
    body = n.render_email(n.prefs(), digest).get_content()
    assert "{}" not in body
    assert "as the agent wrote it" not in body
    assert 'asks about "launch email"' in body


def test_non_empty_payload_is_still_shown():
    items = _waiting_question({"options": ["warm", "formal"]}).waiting()
    assert items[0]["text"] == '{"options": ["warm", "formal"]}'
