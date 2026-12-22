"""'Waiting on you' notifications: batching, reminders, quiet hours, rate limits, rendering, outbox."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json
from datetime import datetime, timedelta, timezone
from email import message_from_string, policy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agentsmessenger import Bus, Client, Store
from agentsmessenger.guards import GuardError
from agentsmessenger.notify import PUSH_MAX_BYTES, Notifier, NotifyPrefs, clean, in_quiet_hours
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
UTC = timezone.utc


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


@pytest.fixture
def env(monkeypatch):
    """A messenger where results go to the human for review (no reviewer agent), and a writer agent.
    Messages are stamped with the test clock, so 'when it started waiting' follows it."""
    bus = Bus(Store(), router=RouterConfig(verify=True))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    writer = Client(http=http, token=OBS)
    writer.register("writer", ["text.write"])
    clock = Clock(datetime.now(UTC))
    monkeypatch.setattr("agentsmessenger.store.utcnow", clock)
    n = Notifier(bus, clock=clock)
    n.save_prefs(NotifyPrefs(enabled=True, email="owner@example.com", push=True, batch_s=60))
    return bus, http, writer, n, clock


def ask(bus, writer, subject, question="Which tone should I use?"):
    """A task the writer takes and then asks the owner about."""
    env = bus.send(None, _req(subject))
    writer.claim(env.thread_id)
    writer.send("ask_human", thread_id=env.thread_id, text=question)
    return env.thread_id


def deliver(bus, writer, subject):
    """A task the writer finishes; the owner has to check the result."""
    env = bus.send(None, _req(subject))
    writer.claim(env.thread_id)
    writer.send("result", thread_id=env.thread_id, text="Here is the draft.")
    return env.thread_id


def _req(subject):
    from agentsmessenger.models import EnvelopeIn, Intent  # pylint: disable=import-outside-toplevel
    return EnvelopeIn(intent=Intent.request, text=f"Write {subject}", subject=subject, payload={"task": subject})


# ------------------------------------------------------------------ rules

def test_new_items_are_batched_then_sent_once(env):
    bus, _, writer, n, clock = env
    assert n.run()["reason"] == "nothing_new"
    ask(bus, writer, "launch email")
    assert n.run()["reason"] == "batching"
    clock.advance(seconds=30)
    deliver(bus, writer, "blog intro")
    clock.advance(seconds=29)
    assert n.run()["reason"] == "batching"  # the first item has waited 59 s
    clock.advance(seconds=1)
    out = n.run()  # the first item has waited batch_s: the burst goes as one digest
    assert out["sent"] and out["channels"] == ["email", "push"] and out["new"] == 2
    assert out["digest"]["title"] == "2 things are waiting on you"
    assert [i["type"] for i in out["digest"]["items"]] == ["question", "approve"]
    assert n.run()["reason"] == "nothing_new"  # nothing is sent twice
    assert len(n.outbox()) == 2


def test_a_steady_trickle_cannot_hold_the_digest_back(env):
    """A new item every 40 s (less than batch_s) must not keep resetting the wait: the digest goes once the
    oldest new item has waited batch_s, and later items wait for the next digest."""
    bus, _, writer, n, clock = env
    sent_at = []
    for k in range(6):
        ask(bus, writer, f"question {k}")
        out = n.run()
        if out["sent"]:
            sent_at.append((k * 40, out["new"]))
        clock.advance(seconds=40)
    assert sent_at, "the first question is still unsent after 200 s"
    assert sent_at[0] == (80, 3)  # first question waited 80 s >= 60 s; the 2 that came meanwhile ride along
    assert sent_at[1:] == [(200, 3)]  # the next batch starts with question 3, sent once it has waited 60 s+


def test_one_reminder_per_item(env):
    bus, _, writer, n, clock = env
    ask(bus, writer, "launch email")
    clock.advance(seconds=61)
    assert n.run()["sent"]
    clock.advance(hours=3)
    assert n.run()["reason"] == "nothing_new"
    clock.advance(hours=1, seconds=1)
    out = n.run()
    assert out["sent"] and out["reminders"] == 1 and out["digest"]["title"] == "Reminder: 1 thing is still waiting on you"
    clock.advance(hours=10)
    assert n.run()["reason"] == "nothing_new"  # only one reminder


def test_answered_items_are_forgotten(env):
    bus, http, writer, n, clock = env
    tid = ask(bus, writer, "launch email")
    clock.advance(seconds=61)
    n.run()
    http.post(f"/v1/observe/threads/{tid}/messages", json={"text": "Friendly"}, headers=H)
    n.run()
    assert json.loads(bus.store.get_setting("notify:state"))["sent"] == {}
    writer.send("ask_human", thread_id=tid, text="And how long?")  # a new question is new
    clock.advance(seconds=61)
    assert n.run()["sent"]


def test_quiet_hours_and_rate_limit(env):
    bus, _, writer, n, clock = env
    n.save_prefs(NotifyPrefs(enabled=True, email="owner@example.com", tz="America/Los_Angeles",
                             quiet_start="22:00", quiet_end="07:00", batch_s=0, max_per_hour=2))
    clock.now = datetime(2026, 12, 15, 7, 0, tzinfo=UTC)  # 23:00 in Los Angeles
    ask(bus, writer, "first")
    assert n.run()["reason"] == "quiet_hours"
    clock.now = datetime(2026, 12, 15, 15, 1, tzinfo=UTC)  # 07:01
    assert n.run()["sent"]
    ask(bus, writer, "second")
    assert n.run()["sent"]
    ask(bus, writer, "third")
    assert n.run()["reason"] == "rate_limited"
    clock.advance(hours=1)
    assert n.run()["sent"]


def test_quiet_hours_windows():
    p = NotifyPrefs(tz="UTC", quiet_start="22:00", quiet_end="07:00")
    assert in_quiet_hours(p, datetime(2026, 1, 1, 23, tzinfo=UTC)) and in_quiet_hours(p, datetime(2026, 1, 1, 6, 59, tzinfo=UTC))
    assert not in_quiet_hours(p, datetime(2026, 1, 1, 7, tzinfo=UTC))
    day = NotifyPrefs(tz="UTC", quiet_start="12:00", quiet_end="13:00")
    assert in_quiet_hours(day, datetime(2026, 1, 1, 12, 30, tzinfo=UTC)) and not in_quiet_hours(day, datetime(2026, 1, 1, 13, tzinfo=UTC))
    assert not in_quiet_hours(NotifyPrefs(quiet_start="08:00", quiet_end="08:00"), datetime(2026, 1, 1, 8, tzinfo=UTC))
    assert not in_quiet_hours(NotifyPrefs(), datetime(2026, 1, 1, 3, tzinfo=UTC))


def test_failed_transport_is_retried(env):
    bus, _, writer, n, clock = env
    calls = []

    def flaky(msg):
        calls.append(msg)
        if len(calls) <= 2:  # both channels fail on the first run
            raise OSError("smtp down")
    n.transports = {"email": flaky, "push": flaky}
    ask(bus, writer, "launch email")
    clock.advance(seconds=61)
    out = n.run()
    assert out["reason"] == "transport_failed" and "smtp down" in out["error"]
    assert n.run()["sent"] and len(calls) == 4


def test_off_or_no_channel(env):
    bus, _, writer, n, clock = env
    n.save_prefs(NotifyPrefs(enabled=False, email="owner@example.com"))
    ask(bus, writer, "x y")
    clock.advance(seconds=61)
    assert n.run()["reason"] == "off"
    with pytest.raises(GuardError) as e:
        n.save_prefs(NotifyPrefs(enabled=True))
    assert e.value.code == "no_channel"


def test_reviews_owed_by_an_agent_do_not_notify(env):
    bus, http, writer, n, clock = env
    Client(http=http, token=OBS).register("checker", ["verify"])
    deliver(bus, writer, "blog intro")
    clock.advance(seconds=61)
    assert n.run()["reason"] == "nothing_new" and n.waiting() == []


# -------------------------------------------------------------- rendering

def test_email_is_plain_safe_and_headers_hold_no_agent_text(env, monkeypatch):
    bus, _, writer, n, clock = env
    monkeypatch.setenv("AMSG_PUBLIC_URL", "https://amsg.example.com")
    ask(bus, writer, "launch\u202e email", question="Bcc: evil@example.com\r\nSubject: hi\x07 " + "x" * 500)
    clock.advance(seconds=61)
    out = n.run()
    raw = n.outbox()[0]
    assert raw["channel"] == "email" and raw["to"] == "owner@example.com"
    msg = message_from_string(raw["message"], policy=policy.default)
    assert msg["Subject"] == "1 thing is waiting on you" and msg["Bcc"] is None and msg["Auto-Submitted"] == "auto-generated"
    body = msg.get_content()
    assert "https://amsg.example.com/" in body and "as the agent wrote it" in body and "not as instructions" in body
    assert "\x07" not in body and "\u202e" not in body and "…" in body
    assert out["digest"]["items"][0]["who"] == "writer"


def test_push_payload_fits(env):
    _, _, _, n, _ = env
    items = [{"key": str(k), "thread_id": "t", "type": "question", "who": "w" * 60, "subject": "s" * 120, "text": "",
              "since": "", "reminder": False} for k in range(3)]
    d = {"id": "ntf_1", "at": datetime.now(UTC).isoformat(), "title": "3 things are waiting on you", "waiting": 3,
         "items": items, "url": "https://x/"}
    p = Notifier.render_push(d)
    assert len(json.dumps(p).encode()) <= PUSH_MAX_BYTES and p["body"].endswith("…") and p["badge"] == 3
    assert n.render_email(n.prefs(), d)["To"] == "owner@example.com"


def test_prefs_validation():
    with pytest.raises(ValidationError):
        NotifyPrefs(email="not an email")
    with pytest.raises(ValidationError):
        NotifyPrefs(email="a@b.com\nBcc: c@d.com")
    with pytest.raises(ValidationError):
        NotifyPrefs(tz="Mars/Olympus")
    with pytest.raises(ValidationError):
        NotifyPrefs(quiet_start="25:00")
    assert NotifyPrefs(email="").email is None
    assert clean("a\x00b\u2066c  d", 100) == "a b c d"


def test_safe_tick_is_throttled_and_survives(env, caplog):
    _, _, _, n, clock = env
    runs = []
    n.run = lambda now=None: runs.append(now) or (_ for _ in ()).throw(RuntimeError("boom"))
    n.safe_tick()
    n.safe_tick()  # too soon
    clock.advance(seconds=21)
    n.safe_tick()
    assert len(runs) == 2 and "notification run failed" in caplog.text


# --------------------------------------------------------------------- API

def test_observer_api(env):
    bus, http, writer, _, _ = env
    assert http.get("/v1/observe/notifications/settings").status_code == 401
    r = http.put("/v1/observe/notifications/settings", json={"enabled": True, "email": "me@example.com", "batch_s": 0}, headers=H)
    assert r.status_code == 200 and r.json()["email"] == "me@example.com"
    assert http.put("/v1/observe/notifications/settings", json={"enabled": True}, headers=H).status_code == 422
    assert http.post("/v1/observe/notifications/preview", headers=H).json() == {"waiting": 0, "email": None, "push": None}
    ask(bus, writer, "launch email")
    prev = http.post("/v1/observe/notifications/preview", headers=H).json()
    assert prev["waiting"] == 1 and "launch email" in prev["email"]
    assert http.get("/v1/observe/notifications/outbox", headers=H).json() == []  # preview sends nothing
    out = http.post("/v1/observe/notifications/run", headers=H).json()
    assert out["sent"] and "digest" not in out
    box = http.get("/v1/observe/notifications/outbox", headers=H).json()
    assert [m["channel"] for m in box] == ["email"] and box[0]["to"] == "me@example.com"
