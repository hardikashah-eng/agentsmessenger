"""Slack decision cards: a decision that waits on the owner again after its card closed gets a new card.

A card closes when its decision stops waiting on the owner. Some decisions come back with the same key:
a result under the owner's review goes back to review once a question asked meanwhile is answered, and a
paused task goes back to its question or review when it's resumed. Each time it waits again, the owner
needs a card with buttons, as the notifier sends a new digest for it.
"""

import json
import time
import urllib.parse
from datetime import datetime, timezone

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.slack import SlackAPI, SlackCards, SlackConfig, signature

SECRET = "test_signing_secret_456"
TOKEN = "xoxb-test-token-not-real"
CHANNEL = "C0DECISION"
APPROVER = "U0OWNER1"


class FakeSlack:
    """Stands in for slack.com/api: records each call and answers like Slack does."""

    def __init__(self):
        self.calls = []
        self._ts = 1700000000

    def __call__(self, method, body):
        self.calls.append((method, json.loads(json.dumps(body))))
        if method == "chat.postMessage":
            self._ts += 1
            return {"ok": True, "channel": body["channel"], "ts": f"{self._ts}.000100"}
        return {"ok": True, "channel": body.get("channel"), "ts": body.get("ts")}

    def posts(self):
        return [b for m, b in self.calls if m == "chat.postMessage"]


def make_env(verify=True):
    bus = Bus(Store(), router=RouterConfig(verify=verify))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    fake = FakeSlack()
    cfg = SlackConfig(bot_token=TOKEN, signing_secret=SECRET, channel=CHANNEL, approvers={APPROVER: "Hardik"})
    cards = SlackCards(bus, cfg, SlackAPI(TOKEN, transport=fake), clock=lambda: datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc),
                       min_interval_s=0)
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add"})).thread_id
    bus.claim(coder, tid)
    return bus, user, coder, fake, cards, tid


def submit(bus, coder, tid):
    req = next(m for m in bus.store.thread_messages(tid) if m.intent == Intent.request)
    return bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=req.seq, payload={"code": "a + b"}))


def click(cards, card, action_id):
    payload = {"type": "block_actions", "user": {"id": APPROVER, "username": "someone", "team_id": "T0TEAM"},
               "team": {"id": "T0TEAM"}, "container": {"type": "message", "message_ts": card["ts"], "channel_id": card["channel"]},
               "actions": [{"type": "button", "action_id": action_id, "block_id": "amsg_decision", "value": card["id"]}]}
    body = urllib.parse.urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()))
    headers = {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": signature(SECRET, stamp, body)}
    return cards.handle(body, headers)


def open_cards(cards):
    return [c for c in cards.cards() if c["status"] == "open"]


def statuses(cards):
    return [(c["kind"], c["status"]) for c in cards.cards()]


def test_an_approval_card_comes_back_after_a_question_asked_during_the_review_is_answered():
    bus, _, coder, fake, cards, tid = make_env()
    result = submit(bus, coder, tid)
    cards.run()
    first = open_cards(cards)[0]
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Which branch should it go to?"))
    cards.run()
    assert statuses(cards) == [("approve", "closed"), ("question", "open")]
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="main"))  # the home page's answer box
    t = bus.get_thread(tid)
    assert t.state.value == "verifying" and t.verification["verifier"] == "human" and t.verification["result_seq"] == result.seq

    assert cards.run()["posted"] == 1
    (again,) = open_cards(cards)
    assert again["key"] == first["key"] == f"{tid}:approve:{result.seq}" and again["id"] != first["id"]
    actions = next(b for b in fake.posts()[-1]["blocks"] if b["type"] == "actions")
    assert [e["action_id"] for e in actions["elements"]] == ["amsg_approve", "amsg_reject"]
    assert click(cards, first, "amsg_approve").body["already"] == "closed"  # the old card stays closed
    assert bus.get_thread(tid).state.value == "verifying"
    assert click(cards, again, "amsg_approve").body["decision"] == "approve"
    assert bus.get_thread(tid).state.value == "done"


def test_an_approval_card_comes_back_when_a_paused_task_is_resumed():
    bus, _, coder, _, cards, tid = make_env()
    submit(bus, coder, tid)
    cards.run()
    bus.human_pause_thread(tid, True)
    cards.run()
    assert statuses(cards) == [("approve", "closed")]
    bus.human_pause_thread(tid, False)
    assert bus.get_thread(tid).state.value == "verifying"
    assert cards.run()["posted"] == 1
    assert [c["kind"] for c in open_cards(cards)] == ["approve"]


def test_a_question_card_comes_back_when_a_paused_task_is_resumed():
    bus, _, coder, _, cards, tid = make_env(verify=False)
    asked = bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Deploy now? (yes/no)"))
    cards.run()
    bus.human_pause_thread(tid, True)
    cards.run()
    assert statuses(cards) == [("question", "closed")]
    bus.human_pause_thread(tid, False)
    assert bus.get_thread(tid).state.value == "waiting_human"
    assert cards.run()["posted"] == 1
    (again,) = open_cards(cards)
    assert again["seq"] == asked.seq and again["options"] == ["Yes", "No"]
    assert click(cards, again, "amsg_answer_0").body["decision"] == "Yes"
    assert bus.get_thread(tid).state.value == "working"


def test_a_decision_still_waiting_gets_only_one_card():
    bus, _, coder, fake, cards, tid = make_env()
    submit(bus, coder, tid)
    cards.run()
    assert cards.run()["posted"] == 0 and cards.run()["posted"] == 0
    assert len(fake.posts()) == 1 and len(open_cards(cards)) == 1


def test_a_decided_card_is_not_posted_again():
    bus, _, coder, fake, cards, tid = make_env(verify=False)
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Deploy now? (yes/no)"))
    cards.run()
    card = open_cards(cards)[0]
    assert click(cards, card, "amsg_answer_1").body["decision"] == "No"
    assert cards.run()["posted"] == 0 and len(fake.posts()) == 1
    assert statuses(cards) == [("question", "decided")]
