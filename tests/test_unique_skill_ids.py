"""One capability card per skill id: duplicates are refused, and cards saved before that still load."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.a2a import agent_card
from agentsmessenger.capability_cards import plain
from agentsmessenger.models import AgentCard, SkillCard
from agentsmessenger.router import matching_capability
from agentsmessenger.server import create_app

OBS = "obs_test"
WRITER = {"id": "helper", "name": "Draft emails", "description": "Writes replies in your tone.", "tags": ["writing"]}
CODER = {"id": "helper", "name": "Fix bugs", "description": "Patches code.", "tags": ["code"]}


def test_card_with_two_skills_sharing_an_id_is_refused():
    with pytest.raises(ValidationError, match="repeated: \\['helper'\\]"):
        AgentCard(name="helper-bot", capabilities=["helper"], skills=[SkillCard(**WRITER), SkillCard(**CODER)])


def test_distinct_skill_ids_are_still_accepted():
    card = AgentCard(name="helper-bot", capabilities=["helper", "fixer"],
                     skills=[SkillCard(**WRITER), SkillCard(**{**CODER, "id": "fixer"})])
    assert [s.id for s in card.skills] == ["helper", "fixer"]


def test_register_and_update_with_duplicate_skill_ids_get_422():
    bus = Bus(Store())
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    dup = {"name": "helper-bot", "capabilities": ["helper"], "skills": [WRITER, CODER]}
    r = http.post("/v1/agents", headers={"Authorization": f"Bearer {OBS}"}, json=dup)
    assert r.status_code == 422
    assert not bus.find_agents()
    r = http.post("/v1/agents", headers={"Authorization": f"Bearer {OBS}"},
                  json={"name": "helper-bot", "capabilities": ["helper"], "skills": [WRITER]})
    assert r.status_code == 201
    token = r.json()["token"]
    r = http.put("/v1/me", headers={"Authorization": f"Bearer {token}"}, json=dup)
    assert r.status_code == 422
    assert [s.name for s in bus.store.get_agent("helper-bot").skills] == ["Draft emails"]


def test_card_saved_with_duplicate_skill_ids_still_loads_with_the_first_card(tmp_path):
    path = str(tmp_path / "amsg.db")
    store = Store(path)
    agent, _ = store.register_agent(AgentCard(name="helper-bot", capabilities=["helper"], skills=[SkillCard(**WRITER)]))
    saved = json.loads(agent.model_dump_json(include=set(AgentCard.model_fields)))
    saved["skills"] = [WRITER, CODER]  # as an older server would have saved it
    with sqlite3.connect(path) as db:
        db.execute("UPDATE agents SET card=? WHERE id=?", (json.dumps(saved), agent.id))
    db.close()

    loaded = Store(path).get_agent("helper-bot")
    assert loaded is not None
    assert [s.name for s in loaded.skills] == ["Draft emails"]
    # The router, the published A2A card and the home page now describe the same card.
    assert matching_capability(loaded, "writing") == "helper"
    assert matching_capability(loaded, "code") is None
    assert [s["name"] for s in agent_card(loaded, "http://x")["skills"]] == ["Draft emails"]
    assert [g["title"] for g in plain(loaded)["good_at"]] == ["Draft emails"]
