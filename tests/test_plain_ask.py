"""The plain-language assign box: who, how much and by when, read from the task itself."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import utcnow
from agentsmessenger.plain_ask import understand, when_words
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
AUTH = {"Authorization": f"Bearer {OBS}"}
LA = "America/Los_Angeles"
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # Monday, 7:00 AM in Los Angeles


def make_env(**router):
    bus = Bus(Store(), router=RouterConfig(**router), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps=(), cost=None):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor="test", cost_hint_usd=cost)
        return c
    return bus, http, agent


def at(text, tz=LA, agents=()):
    return understand(text, list(agents), now=NOW, tz=tz)


def test_deadlines_in_the_owners_time_zone():
    assert at("fix it by 5pm")["deadline"] == "2026-12-15T01:00:00+00:00"   # today 5 PM in LA
    assert at("fix it by 5")["deadline"] == "2026-12-15T01:00:00+00:00"     # "by 5" means the afternoon
    assert at("fix it by 9:30am")["deadline"] == "2026-12-14T17:30:00+00:00"
    assert at("fix it by 6am")["deadline"] == "2026-12-15T14:00:00+00:00"   # already past: tomorrow morning
    assert at("send it by tomorrow")["deadline"] == "2026-12-16T01:00:00+00:00"  # tomorrow, end of day
    assert at("by Friday please")["deadline"] == "2026-12-19T01:00:00+00:00"
    assert at("by monday 9am")["deadline"] == "2026-12-14T17:00:00+00:00"   # still ahead today
    assert at("by monday 6am")["deadline"] == "2026-12-21T14:00:00+00:00"   # passed: next Monday
    assert at("within 2 hours")["deadline"] == "2026-12-14T17:00:00+00:00"
    assert at("in 3 days")["deadline"] == "2026-12-17T15:00:00+00:00"
    assert at("by eod")["deadline"] == "2026-12-15T01:00:00+00:00"
    assert at("by 17:00", tz=None)["deadline"] == "2026-12-14T17:00:00+00:00"  # no zone: UTC
    assert at("by 17:00", tz="Not/AZone")["deadline"] == "2026-12-14T17:00:00+00:00"
    for text in ("written by the team", "by 13pm", "by 25:00", "in 3 bullet points", "a step by step guide"):
        assert at(text)["deadline"] is None, text


def test_tonight_with_a_bare_hour_means_the_evening():
    # NOW is 7:00 AM in Los Angeles; "tonight at 9" is 9 PM there, not 9 AM.
    assert at("fix it by tonight at 9")["deadline"] == "2026-12-15T05:00:00+00:00"
    assert at("fix it by tonight 10:30")["deadline"] == "2026-12-15T06:30:00+00:00"
    assert at("by tonight at 12")["deadline"] == "2026-12-15T08:00:00+00:00"   # the midnight that ends today
    assert at("by tonight at 21:00")["deadline"] == "2026-12-15T05:00:00+00:00"
    assert at("by tonight at 9pm")["deadline"] == "2026-12-15T05:00:00+00:00"
    assert at("by tonight")["deadline"] == "2026-12-15T05:00:00+00:00"
    assert [u["means"] for u in at("by tonight at 9")["understood"]] == ["Due today 9:00 PM"]
    # Said in the afternoon (1:00 PM in LA), it used to be dropped as a morning hour already past.
    afternoon = understand("by tonight at 9", [], now=NOW + timedelta(hours=6), tz=LA)
    assert afternoon["deadline"] == "2026-12-15T05:00:00+00:00"


def test_budget_and_preference():
    got = at("summarize this, under $2.50, as cheap as possible")
    assert got["budget_usd"] == 2.5 and got["prefer"] == "cheapest"
    assert at("budget of 3 dollars")["budget_usd"] == 3.0
    assert at("no more than $1 and be thorough")["prefer"] == "quality"
    assert at("urgent: the site is down")["prefer"] == "fastest"
    assert at("finish under 2 hours")["budget_usd"] is None  # a number without $ or dollars isn't money
    assert at("under $0")["budget_usd"] is None
    assert [u["means"] for u in at("by 5pm under $2")["understood"]] == ["Up to $2.00", "Due today 5:00 PM"]


def test_naming_an_agent():
    bus, _, agent = make_env()
    agent("coder", ["code.task"])
    agent("researcher", ["research"])
    agents = bus.store.list_agents()
    assert at("@coder fix the login bug", agents=agents)["agent"] == "coder"
    assert at("Ask researcher to compare A2A libraries", agents=agents)["agent"] == "researcher"
    assert at("email me@coder.dev about it", agents=agents)["agent"] is None  # an address isn't a mention
    assert at("@nobody do it", agents=agents)["agent"] is None
    bus.human_pause_agent("coder", True)
    assert at("@coder fix it", agents=bus.store.list_agents())["agent"] is None  # paused agents aren't picked


def test_when_words():
    la = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc)
    z = ZoneInfo(LA)
    assert when_words(la, NOW, z) == "today 5:00 PM"
    assert when_words(la + timedelta(days=1), NOW, z) == "tomorrow 5:00 PM"
    assert when_words(la + timedelta(days=4), NOW, z) == "Friday 5:00 PM"
    assert when_words(la + timedelta(days=20), NOW, z) == "Jan 3 5:00 PM"


def test_a_small_hour_with_minutes_means_the_afternoon_like_a_bare_one():
    # NOW is 7:00 AM in Los Angeles. "by 5:30" is 5:30 PM today, as "by 5" is 5 PM, not 5:30 tomorrow morning.
    assert at("fix it by 5:30")["deadline"] == "2026-12-15T01:30:00+00:00"
    assert [u["means"] for u in at("fix it by 5:30")["understood"]] == ["Due today 5:30 PM"]
    assert at("by 7:45")["deadline"] == "2026-12-15T03:45:00+00:00"
    assert at("by friday 4:30")["deadline"] == "2026-12-19T00:30:00+00:00"
    # A leading zero is a 24-hour time, and hours from 8 up keep their morning reading.
    assert at("by 07:30")["deadline"] == "2026-12-14T15:30:00+00:00"
    assert at("by 05:30")["deadline"] == "2026-12-15T13:30:00+00:00"  # already past: tomorrow morning
    assert at("by 9:15")["deadline"] == "2026-12-14T17:15:00+00:00"
    assert at("by 5:30am")["deadline"] == "2026-12-15T13:30:00+00:00"


def test_preview_says_who_and_what_without_sending():
    bus, http, agent = make_env()
    agent("cheap-coder", ["code.task"], cost=0.01)
    agent("pricey-coder", ["code.task"], cost=0.50)
    p = http.post("/v1/observe/ask/preview", json={"text": "fix the failing unit tests under $1"}, headers=AUTH).json()
    assert p["ok"] and p["who"] == "cheap-coder" and p["kind"] == "code" and p["budget_usd"] == 1.0
    assert p["summary"] == "Goes to cheap-coder · checked by another agent · Up to $1.00 · about $0.01"
    p = http.post("/v1/observe/ask/preview", json={"text": "@pricey-coder fix the failing unit tests"}, headers=AUTH).json()
    assert p["who"] == "pricey-coder" and p["summary"].startswith("Goes to pricey-coder")
    p = http.post("/v1/observe/ask/preview", json={"text": "@pricey-coder fix the tests under $0.10"}, headers=AUTH).json()
    assert not p["ok"] and "over the budget" in p["summary"]
    p = http.post("/v1/observe/ask/preview", json={"text": "write a poem"}, headers=AUTH).json()
    assert not p["ok"] and p["who"] is None
    assert not bus.store.list_threads()  # nothing was sent
    assert http.post("/v1/observe/ask/preview", json={"text": "fix it"}).status_code == 401


def test_sending_to_a_named_agent_sets_budget_deadline_and_keeps_failover():
    bus, http, agent = make_env(claim_timeout_s=30)
    agent("a-coder", ["code.task"], cost=0.01)
    b = agent("b-coder", ["code.task"], cost=0.20)
    r = http.post("/v1/observe/ask", json={"text": "@b-coder fix the date bug within 2 hours, under $5", "tz": LA},
                  headers=AUTH)
    assert r.status_code == 201 and r.json()["agent"] == "b-coder"
    t = bus.get_thread(r.json()["thread_id"])
    assert t.assigned_to == b.me()["id"] and t.kind == "code" and t.budget_usd == 5.0
    assert t.deadline and timedelta(minutes=119) < t.deadline - utcnow() <= timedelta(hours=2)
    got = [d for d in b.inbox() if d.get("route")]
    assert got and got[0]["route"] == {"kind": "work", "capability": "code.task"}
    assert bus.tick(utcnow() + timedelta(seconds=31)) == [t.id]  # b-coder never picks it up: a-coder gets it
    assert bus.get_thread(t.id).assigned_to != b.me()["id"]


def test_sending_unnamed_uses_the_written_preference():
    bus, http, agent = make_env()
    cheap = agent("cheap-coder", ["code.task"], cost=0.01)
    agent("pricey-coder", ["code.task"], cost=0.50)
    r = http.post("/v1/observe/ask", json={"text": "refactor the parser, as cheap as possible"}, headers=AUTH).json()
    t = bus.get_thread(r["thread_id"])
    assert t.assigned_to == cheap.me()["id"] and t.routing["strategy"] == "cheapest"
    r = http.post("/v1/observe/ask", json={"text": "write a sonnet"}, headers=AUTH)
    assert r.status_code == 409
    r = http.post("/v1/observe/ask", json={"text": "@pricey-coder fix it under $0.10"}, headers=AUTH)
    assert r.status_code == 409
