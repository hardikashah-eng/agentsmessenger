"""Capability cards: skills imported from A2A Agent Cards, used by the router and shown in plain words."""

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, MessengerError, Store
from agentsmessenger.capability_cards import card_from_a2a, plain, skill_to_a2a, skills_from_a2a
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import AgentCard, SkillCard
from agentsmessenger.router import RouterConfig, skill_kinds
from agentsmessenger.server import create_app

OBS = "obs_test"

REMOTE_CARD = {
    "name": "Mail Helper", "description": "Drafts and tidies email.",
    "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain", "application/json"],
    "skills": [
        {"id": "draft email", "name": "Draft an email", "description": "Writes a reply in your tone.",
         "tags": ["writing", "email"], "examples": ["Reply to Sam and say yes to Tuesday", " "],
         "outputModes": ["text/markdown"]},
        {"id": "draft email", "name": "duplicate"},
        {"name": "no id"},
        "not a skill",
        {"id": "inbox-triage", "name": "Triage", "description": "Sorts an inbox into urgent and later.",
         "input_modes": ["application/json"]},
    ],
}


def make_env():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))

    def agent(name, caps=(), **card):
        c = Client(http=http, token=OBS)
        c.register(name, list(caps), vendor="test", **card)
        return c
    return bus, http, agent


def test_skills_from_a2a_card_keep_names_tags_examples_and_modes():
    skills = skills_from_a2a(REMOTE_CARD)
    assert [s.id for s in skills] == ["draft-email", "inbox-triage"]  # sanitized, de-duplicated, junk skipped
    draft, triage = skills[0], skills[1]
    assert draft.name == "Draft an email" and draft.tags == ["writing", "email"]
    assert draft.examples == ["Reply to Sam and say yes to Tuesday"]
    assert draft.input_modes == ["text/plain"]  # falls back to the card's defaults
    assert draft.output_modes == ["text/markdown"]  # the skill's own modes win
    assert triage.input_modes == ["application/json"]  # snake_case (A2A 1.0 JSON) is accepted too
    imported = card_from_a2a(REMOTE_CARD)
    assert imported["capabilities"] == ["draft-email", "inbox-triage"]
    assert imported["description"] == "Drafts and tidies email."


def test_skills_from_a2a_card_tolerates_missing_or_odd_fields():
    assert not skills_from_a2a({})
    assert not skills_from_a2a({"skills": "nope"})
    many = {"skills": [{"id": f"s{i}", "tags": "not-a-list", "examples": [1, None, "x" * 400]} for i in range(50)]}
    skills = skills_from_a2a(many)
    assert len(skills) == 32
    assert skills[0].tags == [] and skills[0].examples == ["1", "x" * 300]


def test_skill_kinds_from_tags_then_words():
    assert skill_kinds(SkillCard(id="draft-email", tags=["writing"])) == ["writing"]
    assert skill_kinds(SkillCard(id="x1", description="Fix bugs in Python code")) == ["code"]
    assert skill_kinds(SkillCard(id="x2", examples=["Summarize this meeting into key points"])) == ["summarize"]
    assert not skill_kinds(SkillCard(id="x3", name="Wave hello"))


def test_skills_must_describe_the_agents_own_capabilities():
    with pytest.raises(ValueError):
        AgentCard(name="a", capabilities=["text.write"], skills=[SkillCard(id="code.task")])
    _, http, _ = make_env()
    r = http.post("/v1/agents", headers={"Authorization": f"Bearer {OBS}"},
                  json={"name": "bad", "capabilities": ["a"], "skills": [{"id": "b"}]})
    assert r.status_code == 422


def test_router_sends_writing_work_to_an_a2a_skill_tagged_writing():
    bus, _, agent = make_env()
    user = agent("user")
    with pytest.raises(MessengerError):  # nobody can write yet: a bare "draft-email" capability means nothing to the router
        agent("bare", ["draft-email"])
        user.ask("Please write a short email to the team about Friday")
    skills = [s.model_dump() for s in skills_from_a2a(REMOTE_CARD)]
    mail = agent("mail-helper", ["draft-email", "inbox-triage"], skills=skills)
    t = bus.get_thread(user.ask("Please write a short email to the team about Friday")["thread_id"])
    assert t.kind == "writing" and t.assigned_to == mail.me()["id"] and t.capability == "draft-email"


def test_review_skills_never_take_the_work():
    bus, _, agent = make_env()
    user = agent("user")
    agent("checker", ["verify.writing"], skills=[{"id": "verify.writing", "tags": ["writing"]}])
    with pytest.raises(MessengerError):
        user.ask("Please write a haiku about the sea")
    assert not bus.store.list_threads()


def test_a2a_agent_card_exports_capability_cards():
    _, http, agent = make_env()
    mail = agent("mail-helper", ["draft-email", "general"], skills=[s.model_dump() for s in skills_from_a2a(REMOTE_CARD)[:1]])
    card = http.get("/a2a/mail-helper/.well-known/agent-card.json", headers={"Authorization": f"Bearer {mail.token}"}).json()
    by_id = {s["id"]: s for s in card["skills"]}
    assert by_id["draft-email"]["name"] == "Draft an email"
    assert by_id["draft-email"]["examples"] == ["Reply to Sam and say yes to Tuesday"]
    assert by_id["draft-email"]["outputModes"] == ["text/markdown"]
    assert by_id["general"] == {"id": "general", "name": "general", "description": "mail-helper offers general", "tags": ["general"]}
    assert skill_to_a2a(None, "code.task", "x")["tags"] == ["code", "task"]


def test_home_page_says_what_each_agent_is_good_at():
    bus, http, agent = make_env()
    agent("mail-helper", ["draft-email", "inbox-triage"], skills=[s.model_dump() for s in skills_from_a2a(REMOTE_CARD)])
    agent("coder", ["code.task"])
    home = {a["name"]: a for a in http.get("/v1/observe/home", headers={"Authorization": f"Bearer {OBS}"}).json()["agents"]}
    mail = home["mail-helper"]["good_at"]
    assert mail["summary"] == "Writing"
    assert mail["examples"] == ["Reply to Sam and say yes to Tuesday"]
    assert mail["accepts"] == ["text", "structured data"] and mail["returns"] == ["Markdown", "text", "structured data"]
    assert [g["title"] for g in mail["good_at"]] == ["Draft an email", "Triage"]
    assert home["coder"]["good_at"]["summary"] == "Coding"
    plain_card = plain(bus.store.get_agent("coder"))
    assert plain_card["good_at"] == [{"capability": "code.task", "title": "Coding", "about": "", "work": ["code"]}]
