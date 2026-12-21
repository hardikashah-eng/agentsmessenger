"""Slack decision cards: posting, signed clicks, approvers, idempotency, and the decision reaching the agent."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent
from agentsmessenger.router import RouterConfig
from agentsmessenger.slack import (
    STATE_KEY, SlackAPI, SlackCards, SlackConfig, SlackError, card_blocks, options_for, parse_approvers, signature,
    verify_request,
)

SECRET = "test_signing_secret_123"
TOKEN = "xoxb-test-token-not-real"
CHANNEL = "C0DECISION"
APPROVER = "U0OWNER1"
UTC = timezone.utc


class FakeSlack:
    """Stands in for slack.com/api: records each call and answers like Slack does."""

    def __init__(self):
        self.calls = []
        self.fail = {}  # method -> error code to return
        self._ts = 1700000000

    def __call__(self, method, body):
        self.calls.append((method, json.loads(json.dumps(body))))
        if method in self.fail:
            return {"ok": False, "error": self.fail[method]}
        if method == "chat.postMessage":
            self._ts += 1
            return {"ok": True, "channel": body["channel"], "ts": f"{self._ts}.000100"}
        return {"ok": True, "channel": body.get("channel"), "ts": body.get("ts")}

    def of(self, method):
        return [b for m, b in self.calls if m == method]


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


def config(**kw):
    base = {"bot_token": TOKEN, "signing_secret": SECRET, "channel": CHANNEL, "approvers": {APPROVER: "Hardik"}}
    return SlackConfig(**{**base, **kw})


@pytest.fixture
def env():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    fake = FakeSlack()
    cards = SlackCards(bus, config(), SlackAPI(TOKEN, transport=fake), clock=Clock(), min_interval_s=0)
    return bus, user, coder, fake, cards


def ask(bus, user, coder, question="Deploy to production?", **payload):
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(agent="coder"), payload={"task": "ship"})).thread_id
    bus.claim(coder, tid)
    asked = bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text=question, payload=payload))
    return tid, asked


def click(cards, card, action_id, user=APPROVER, at=None, secret=SECRET, channel=None, ts=None, value=None, team="T0TEAM"):
    payload = {"type": "block_actions", "user": {"id": user, "username": "someone", "team_id": team}, "team": {"id": team},
               "container": {"type": "message", "message_ts": ts or card["ts"], "channel_id": channel or card["channel"]},
               "channel": {"id": channel or card["channel"]}, "message": {"ts": ts or card["ts"]},
               "response_url": "https://hooks.slack.com/actions/T0TEAM/1/xyz",
               "actions": [{"type": "button", "action_id": action_id, "block_id": "amsg_decision",
                            "value": value or card["id"], "action_ts": "1700000001.1"}]}
    body = urllib.parse.urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(at if at is not None else time.time()))
    headers = {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": signature(secret, stamp, body),
               "Content-Type": "application/x-www-form-urlencoded"}
    return cards.handle(body, headers)


def texts(blocks):
    """Every piece of text on a card, joined, as a person would read it."""
    out = []
    for b in blocks:
        out += [b["text"]["text"]] if "text" in b else []
        out += [e["text"] if isinstance(e["text"], str) else e["text"]["text"] for e in b.get("elements", []) if "text" in e]
    return "\n".join(out)


def only_card(cards):
    (card,) = cards.cards()
    return card


# ---------------------------------------------------------------- config
def test_off_by_default_and_secrets_never_shown():
    cfg = SlackConfig.from_env({})
    assert not cfg.enabled
    assert cfg.missing() == ["AMSG_SLACK_BOT_TOKEN", "AMSG_SLACK_SIGNING_SECRET", "AMSG_SLACK_CHANNEL", "AMSG_SLACK_APPROVERS"]
    bus = Bus(Store())
    cards = SlackCards(bus, cfg, SlackAPI("", transport=FakeSlack()))
    assert cards.run()["reason"] == "off"
    assert cards.handle(b"payload=%7B%7D", {}).status == 404
    full = SlackConfig.from_env({"AMSG_SLACK_BOT_TOKEN": TOKEN, "AMSG_SLACK_SIGNING_SECRET": SECRET,
                                 "AMSG_SLACK_CHANNEL": CHANNEL, "AMSG_SLACK_APPROVERS": f"{APPROVER}=Hardik"})
    assert full.enabled and full.approvers == {APPROVER: "Hardik"}
    for shown in (repr(full), repr(SlackAPI(TOKEN)), json.dumps(SlackCards(bus, full, SlackAPI(TOKEN)).status())):
        assert TOKEN not in shown and SECRET not in shown


def test_approvers_must_be_slack_user_ids():
    assert parse_approvers(" U0AAA=Hardik , W0BBB, hardik@example.com, =x, U0CCC= ") == \
        {"U0AAA": "Hardik", "W0BBB": "W0BBB", "U0CCC": "U0CCC"}
    assert "AMSG_SLACK_CHANNEL" in config(channel="#general").missing()  # an ID, not a name


# ------------------------------------------------------------ signatures
def test_signature_matches_slacks_documented_example():
    body = (b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow&channel_id=G8PSS9T3V"
            b"&channel_name=foobar&user_id=U2CERLKJA&user_name=roadrunner&command=%2Fwebhook-collect&text="
            b"&response_url=https%3A%2F%2Fhooks.slack.com%2Fcommands%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN"
            b"&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c")
    sig = "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"
    assert signature("8f742231b10e8888abcd99yyyzzz85a5", "1531420618", body) == sig
    headers = {"x-slack-request-timestamp": "1531420618", "X-SLACK-SIGNATURE": sig}  # header case doesn't matter
    assert verify_request("8f742231b10e8888abcd99yyyzzz85a5", headers, body, now=1531420618 + 60) is None
    assert verify_request("8f742231b10e8888abcd99yyyzzz85a5", headers, body, now=1531420618 + 301) == "stale_timestamp"
    assert verify_request("8f742231b10e8888abcd99yyyzzz85a5", headers, body, now=1531420618 - 301) == "stale_timestamp"
    assert verify_request("8f742231b10e8888abcd99yyyzzz85a5", headers, body + b"x", now=1531420618) == "bad_signature"
    assert verify_request("another_secret", headers, body, now=1531420618) == "bad_signature"
    assert verify_request("s", {}, body) == "missing_signature"
    assert verify_request("s", {"X-Slack-Request-Timestamp": "soon", "X-Slack-Signature": "v0=1"}, body) == "bad_timestamp"


# ------------------------------------------------------------- posting
def test_a_question_becomes_a_card_with_a_button_per_option(env):
    bus, user, coder, fake, cards = env
    tid, asked = ask(bus, user, coder, "Which region? <!channel> <https://evil.example|click>",
                     options=["us-east", {"label": "eu-west"}, "US-EAST", "", 7])
    out = cards.run()
    assert out["posted"] == 1 and out["waiting"] == 1
    (post,) = fake.of("chat.postMessage")
    assert post["channel"] == CHANNEL and post["unfurl_links"] is False
    actions = next(b for b in post["blocks"] if b["type"] == "actions")
    labels = [e["text"]["text"] for e in actions["elements"] if e["action_id"].startswith("amsg_answer_")]
    assert labels == ["us-east", "eu-west", "7"]  # duplicates and blanks dropped
    card = only_card(cards)
    assert {e["value"] for e in actions["elements"] if "value" in e} == {card["id"]}
    assert card["key"] == f"{tid}:question:{asked.seq}" and card["status"] == "open" and card["ts"]
    # Agent text goes in plain_text only, so it can't @channel or make links; the fallback text escapes < > &.
    question = [b for b in post["blocks"] if b["type"] == "section" and "Which region" in b["text"]["text"]]
    assert question and question[0]["text"]["type"] == "plain_text"
    assert "<" not in post["text"] and "coder has a question" in json.dumps(post["blocks"])
    assert cards.run()["posted"] == 0 and len(fake.of("chat.postMessage")) == 1  # never posted twice


def test_yes_no_questions_get_two_buttons_and_free_text_questions_get_a_link(env, monkeypatch):
    bus, user, coder, fake, cards = env
    monkeypatch.setenv("AMSG_PUBLIC_URL", "https://amsg.example.com")
    ask(bus, user, coder, "Merge the PR? (yes/no)")
    ask(bus, user, coder, "What should the release be called?")
    cards.run()
    yes_no, free = fake.of("chat.postMessage")
    labels = [e["text"]["text"] for b in yes_no["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert labels == ["Yes", "No", "Open in messenger"]
    elements = [e for b in free["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert [e["action_id"] for e in elements] == ["amsg_open"] and elements[0]["url"] == "https://amsg.example.com/"
    assert "needs a written answer" in json.dumps(free["blocks"])
    assert options_for({"options": ["a"] * 1 + [f"o{i}" for i in range(9)]}, None) == ["a", "o0", "o1", "o2", "o3"]


def test_failed_posts_retry_with_backoff_and_never_log_the_token(env, caplog):
    bus, user, coder, fake, cards = env
    ask(bus, user, coder, "Go? (yes/no)")
    fake.fail["chat.postMessage"] = "not_in_channel"
    out = cards.run()
    assert out["failed"] == 1 and cards.cards() == []
    assert cards.status()["failures"][0]["error"] == "not_in_channel"
    del fake.fail["chat.postMessage"]
    assert cards.run()["posted"] == 0  # backing off for a minute
    cards.clock.now += timedelta(seconds=61)
    assert cards.run()["posted"] == 1 and cards.status()["failures"] == []
    assert TOKEN not in caplog.text and SECRET not in caplog.text


# ------------------------------------------------------------- clicking
def test_an_approver_answers_from_slack_and_the_waiting_agent_gets_it(env):
    bus, user, coder, fake, cards = env
    tid, asked = ask(bus, user, coder, "Which region?", options=["us-east", "eu-west"])
    cards.run()
    card = only_card(cards)
    out = click(cards, card, "amsg_answer_1")
    assert out.status == 200 and out.body["decision"] == "eu-west" and out.body["decided_by"] == "Hardik"
    # What Task.ask_human waits for: the first human message after its question.
    answer = next(d.envelope for d in bus.read_thread(coder, tid, asked.seq) if d.envelope.sender_kind == "human")
    assert answer.text == "eu-west" and answer.in_reply_to == asked.seq
    assert answer.payload["via"] == "slack" and answer.payload["decided_by"] == "Hardik"
    assert bus.get_thread(tid).state.value == "working"
    out.run_after()  # the card loses its buttons and says who decided
    (update,) = fake.of("chat.update")
    assert update["ts"] == card["ts"] and update["channel"] == CHANNEL
    assert not [b for b in update["blocks"] if b["type"] == "actions"]
    assert 'Answered "eu-west" by Hardik in Slack, 2026-12-21 15:00 UTC.' in texts(update["blocks"])
    assert only_card(cards)["status"] == "decided" and only_card(cards)["synced"]


def test_double_clicks_and_slack_retries_record_one_answer(env):
    bus, user, coder, fake, cards = env
    tid, asked = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    card = only_card(cards)
    first = click(cards, card, "amsg_answer_0")
    second = click(cards, card, "amsg_answer_1")  # a second click, or Slack sending the same request again
    third = click(cards, card, "amsg_answer_0")
    assert first.body["decision"] == "Yes"
    assert second.status == 200 and second.body["already"] == "decided" and third.body["already"] == "decided"
    humans = [d for d in bus.read_thread(None, tid, asked.seq) if d.envelope.sender_kind == "human"]
    assert len(humans) == 1
    second.run_after()
    (note,) = fake.of("chat.postEphemeral")
    assert note["user"] == APPROVER and "Answered \"Yes\" by Hardik" in note["text"]


def test_bad_signatures_stale_clicks_and_strangers_are_refused(env):
    bus, user, coder, fake, cards = env
    tid, asked = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    card = only_card(cards)
    assert click(cards, card, "amsg_answer_0", secret="wrong").status == 401
    assert click(cards, card, "amsg_answer_0", at=time.time() - 6 * 60).status == 401  # replayed or delayed
    stranger = click(cards, card, "amsg_answer_0", user="U0STRANGER")
    assert stranger.status == 200 and stranger.body["error"] == "not_an_approver"
    stranger.run_after()
    assert "not on this messenger's approver list" in fake.of("chat.postEphemeral")[0]["text"]
    assert click(cards, card, "amsg_answer_0", ts="1.2").body["error"] == "unknown_card"  # value moved to another message
    assert click(cards, card, "amsg_answer_0", value="sc_forged").body["error"] == "unknown_card"
    assert click(cards, card, "amsg_answer_9").body["error"] == "unknown_action"
    assert click(cards, card, "amsg_open").body["ignored"]
    assert bus.get_thread(tid).state.value == "waiting_human"
    assert not [d for d in bus.read_thread(None, tid, asked.seq) if d.envelope.sender_kind == "human"]
    assert only_card(cards)["status"] == "open"


def signed(body):
    stamp = str(int(time.time()))
    return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": signature(SECRET, stamp, body)}


def test_signed_but_malformed_or_other_payloads_change_nothing(env):
    _, _, _, _, cards = env
    for body in (b"nothing=here", b"payload=not-json", b"payload=%5B%5D"):
        assert cards.handle(body, signed(body)).status in (200, 400)
    assert cards.handle(b"payload=not-json", signed(b"payload=not-json")).body["error"] == "bad_payload"
    other = urllib.parse.urlencode({"payload": json.dumps({"type": "view_submission"})}).encode()
    assert cards.handle(other, signed(other)).body["ignored"]
    odd = urllib.parse.urlencode({"payload": json.dumps({"type": "block_actions", "actions": {"0": 1}, "user": "x"})}).encode()
    assert cards.handle(odd, signed(odd)).body["ignored"]


def test_another_workspace_is_refused_when_a_team_is_set(env):
    bus, user, coder, _, _ = env
    cards = SlackCards(bus, config(team="T0TEAM"), SlackAPI(TOKEN, transport=FakeSlack()), min_interval_s=0)
    ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    card = only_card(cards)
    assert click(cards, card, "amsg_answer_0", team="T0OTHER").body["error"] == "wrong_workspace"
    assert click(cards, card, "amsg_answer_0").body["decision"] == "Yes"


def test_a_question_answered_on_the_home_page_closes_its_card(env):
    bus, user, coder, fake, cards = env
    tid, _ = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    card = only_card(cards)
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="yes"))  # the home page's answer box
    late = click(cards, card, "amsg_answer_1")  # clicked before the card caught up
    assert late.body["already"] == "closed"
    assert sum(d.envelope.sender_kind == "human" for d in bus.read_thread(None, tid)) == 1
    late.run_after()
    assert "Closed: this was answered or decided outside Slack" in json.dumps(fake.of("chat.update")[-1]["blocks"])


def test_the_next_run_closes_cards_decided_elsewhere_and_retries_failed_updates(env):
    bus, user, coder, fake, cards = env
    tid, _ = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="no"))
    fake.fail["chat.update"] = "ratelimited"
    assert cards.run()["updated"] == 0 and only_card(cards)["status"] == "closed" and not only_card(cards)["synced"]
    del fake.fail["chat.update"]
    assert cards.run()["updated"] == 1 and only_card(cards)["synced"]
    assert cards.run()["updated"] == 0


def test_a_deleted_card_is_not_retried_forever(env):
    bus, user, coder, fake, cards = env
    tid, _ = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="no"))
    fake.fail["chat.update"] = "message_not_found"  # someone deleted the card in Slack
    cards.run()
    assert only_card(cards)["synced"] and cards.run()["updated"] == 0


def test_a_new_question_in_the_same_thread_gets_a_new_card(env):
    bus, user, coder, _, cards = env
    tid, _ = ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    click(cards, only_card(cards), "amsg_answer_0")
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.ask_human, text="Also tag it? (yes/no)"))
    assert cards.run()["posted"] == 1 and [c["status"] for c in cards.cards()] == ["decided", "open"]


# ------------------------------------------------------------ approvals
def approval_env(verify=True):
    bus = Bus(Store(), router=RouterConfig(verify=verify))
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    fake = FakeSlack()
    cards = SlackCards(bus, config(), SlackAPI(TOKEN, transport=fake), clock=Clock(), min_interval_s=0)
    tid = bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), payload={"task": "add"})).thread_id
    bus.claim(coder, tid)
    req = next(m for m in bus.store.thread_messages(tid) if m.intent == Intent.request)
    result = bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=req.seq, payload={"code": "a + b"}))
    return bus, coder, fake, cards, tid, result


def test_a_result_only_the_owner_can_check_is_approved_from_slack():
    bus, coder, fake, cards, tid, result = approval_env()
    t = bus.get_thread(tid)
    assert t.state.value == "verifying" and t.verification["verifier"] == "human"  # no reviewer agent
    cards.run()
    (post,) = fake.of("chat.postMessage")
    actions = next(b for b in post["blocks"] if b["type"] == "actions")
    assert [e["action_id"] for e in actions["elements"]] == ["amsg_approve", "amsg_reject"]
    assert actions["elements"][1]["style"] == "danger" and "confirm" in actions["elements"][1]
    card = only_card(cards)
    assert card["key"] == f"{tid}:approve:{result.seq}" and card["result_seq"] == result.seq
    out = click(cards, card, "amsg_approve")
    assert out.body["decision"] == "approve"
    t = bus.get_thread(tid)
    assert t.state.value == "done" and t.verification["status"] == "approved"
    assert bus.store.stats(coder.id)["approved"] == 1
    assert "Approved in Slack by Hardik" in t.verification["history"][-1]["notes"]
    assert click(cards, card, "amsg_reject").body["already"] == "decided"
    assert bus.get_thread(tid).state.value == "done"


def test_sending_back_from_slack_returns_the_work_to_the_worker():
    bus, _, _, cards, tid, _ = approval_env()
    cards.run()
    assert click(cards, only_card(cards), "amsg_reject").body["decision"] == "reject"
    t = bus.get_thread(tid)
    assert t.state.value == "working" and t.verification["history"][-1]["verdict"] == "reject"


def test_an_approval_card_is_bound_to_the_result_it_shows():
    bus, coder, _, cards, tid, result = approval_env()
    cards.run()
    old = only_card(cards)
    # The worker posts a newer result before the owner clicks: the old card can't approve it.
    bus.send(coder, EnvelopeIn(thread_id=tid, intent=Intent.result, in_reply_to=result.seq, payload={"code": "b + a"}))
    assert bus.get_thread(tid).verification["result_seq"] != result.seq
    assert click(cards, old, "amsg_approve").body["already"] == "closed"
    assert bus.get_thread(tid).state.value == "verifying"
    cards.run()
    new = [c for c in cards.cards() if c["status"] == "open"]
    assert len(new) == 1 and new[0]["result_seq"] == bus.get_thread(tid).verification["result_seq"]


def test_work_that_changed_hands_is_reviewed_on_the_home_page():
    bus, _, fake, cards, tid, _ = approval_env()
    t = bus.get_thread(tid)
    seq = next(iter(t.routing.setdefault("messages", {})), None) or "1"
    t.routing["messages"][str(seq)] = {"kind": "work", "handoff": True}
    bus.store.save_thread(t)
    assert bus.handoff_review_seq(bus.get_thread(tid)) is not None
    cards.run()
    (post,) = fake.of("chat.postMessage")
    assert not [e for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]
                if e["action_id"] in ("amsg_approve", "amsg_reject")]
    assert "changed hands" in json.dumps(post["blocks"])
    assert click(cards, only_card(cards), "amsg_approve").body["error"] == "unknown_action"
    assert bus.get_thread(tid).state.value == "verifying"


def test_card_blocks_stay_inside_slack_limits():
    card = {"id": "sc_1", "kind": "question", "who": "w" * 500, "subject": "s" * 5000, "text": "t" * 10_000,
            "options": ["o" * 200], "status": "open"}
    text, blocks = card_blocks(card, "")
    assert len(text) <= 300 and len(blocks[0]["text"]["text"]) <= 150
    assert all(len(b["text"]["text"]) <= 3000 for b in blocks if b["type"] == "section")
    assert len(blocks[-1]["elements"][0]["text"]["text"]) <= 75


def test_the_https_transport_sends_the_token_only_in_the_header(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @staticmethod
        def read():
            return b'{"ok": true, "ts": "1.1", "channel": "C0DECISION"}'

    def fake_urlopen(req, timeout):
        seen.update(url=req.full_url, auth=req.get_header("Authorization"), body=req.data.decode(), timeout=timeout)
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert SlackAPI(TOKEN).post(CHANNEL, "hi", [])["ts"] == "1.1"
    assert seen["url"] == "https://slack.com/api/chat.postMessage" and seen["auth"] == f"Bearer {TOKEN}"
    assert TOKEN not in seen["body"]
    with pytest.raises(SlackError) as e:
        SlackAPI(TOKEN, transport=lambda m, b: {"ok": False, "error": "invalid_auth"}).post(CHANNEL, "x", [])
    assert e.value.code == "invalid_auth" and TOKEN not in str(e.value)


def test_state_is_kept_in_settings(env):
    bus, user, coder, _, cards = env
    ask(bus, user, coder, "Go? (yes/no)")
    cards.run()
    assert json.loads(bus.store.get_setting(STATE_KEY))["cards"]
    again = SlackCards(bus, config(), SlackAPI(TOKEN, transport=FakeSlack()), min_interval_s=0)
    assert again.run()["posted"] == 0  # a restart doesn't post the card again


# ------------------------------------------------------------- over HTTP
def slack_app(monkeypatch):
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from agentsmessenger.server import create_app  # pylint: disable=import-outside-toplevel
    for k, v in {"AMSG_SLACK_BOT_TOKEN": TOKEN, "AMSG_SLACK_SIGNING_SECRET": SECRET, "AMSG_SLACK_CHANNEL": CHANNEL,
                 "AMSG_SLACK_APPROVERS": f"{APPROVER}=Hardik"}.items():
        monkeypatch.setenv(k, v)
    bus = Bus(Store(), router=RouterConfig(verify=False))
    app = create_app(bus, observer_token="obs_test", tick_seconds=0)
    fake = FakeSlack()
    app.state.slack.api = SlackAPI(TOKEN, transport=fake)
    return bus, TestClient(app), fake, app.state.slack


def test_http_interactivity_endpoint_records_the_click_and_updates_the_card(monkeypatch):
    bus, http, fake, cards = slack_app(monkeypatch)
    user, _ = bus.register(AgentCard(name="user"))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    tid, _ = ask(bus, user, coder, "Go? (yes/no)")
    auth = {"Authorization": "Bearer obs_test"}
    assert http.post("/v1/observe/slack/run", headers=auth).json()["posted"] == 1
    status = http.get("/v1/observe/slack", headers=auth).json()
    assert status["enabled"] and status["open"] == 1 and TOKEN not in json.dumps(status)
    assert http.get("/v1/observe/slack").status_code == 401
    card = only_card(cards)
    payload = {"type": "block_actions", "user": {"id": APPROVER}, "container": {"message_ts": card["ts"], "channel_id": CHANNEL},
               "actions": [{"action_id": "amsg_answer_0", "value": card["id"]}]}
    body = urllib.parse.urlencode({"payload": json.dumps(payload)})
    stamp = str(int(time.time()))
    headers = {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": signature(SECRET, stamp, body.encode()),
               "Content-Type": "application/x-www-form-urlencoded"}
    r = http.post("/v1/slack/interactions", content=body, headers=headers)
    assert r.status_code == 200 and r.content == b""
    assert bus.get_thread(tid).state.value == "working"
    assert fake.of("chat.update")  # the background task ran after the answer
    bad = {**headers, "X-Slack-Signature": "v0=" + "0" * 64}
    assert http.post("/v1/slack/interactions", content=body, headers=bad).status_code == 401


def test_http_interactivity_endpoint_is_off_without_settings():
    from fastapi.testclient import TestClient  # pylint: disable=import-outside-toplevel
    from agentsmessenger.server import create_app  # pylint: disable=import-outside-toplevel
    http = TestClient(create_app(Bus(Store()), observer_token="obs_test", tick_seconds=0))
    assert http.post("/v1/slack/interactions", content=b"payload=%7B%7D").status_code == 404
    status = http.get("/v1/observe/slack", headers={"Authorization": "Bearer obs_test"}).json()
    assert status["enabled"] is False and "AMSG_SLACK_BOT_TOKEN" in status["missing"]
