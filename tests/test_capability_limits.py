"""Capability lists: a count limit and a character rule on agent cards, records saved before them still load.

The inbox query binds one SQL variable per capability of the agent reading it, so a card with an
unbounded list could push that agent's inbox (and its check-in and stream) past SQLite's variable limit.
"""

import json
import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.capability_cards import MAX_SKILLS
from agentsmessenger.models import MAX_CAPABILITIES, AgentCard, EnvelopeIn, SkillCard


def caps(n: int) -> list[str]:
    return [f"cap{i:03d}.task" for i in range(n)]


def test_card_rejects_more_capabilities_than_the_limit():
    with pytest.raises(ValidationError):
        AgentCard(name="wide", capabilities=caps(MAX_CAPABILITIES + 1))


def test_bus_registers_a_card_at_the_limit_and_its_inbox_reads():
    bus = Bus(Store())
    wide, _ = bus.register(AgentCard(name="wide", capabilities=caps(MAX_CAPABILITIES)))
    asker, _ = bus.register(AgentCard(name="asker"))
    bus.send(asker, EnvelopeIn(to={"capability": "cap063.task"}, intent="request", subject="last one", text="please"))
    assert len(wide.capabilities) == MAX_CAPABILITIES
    assert "please" in [e.text for e in bus.store.inbox(wide.id, 0)]


def test_limit_keeps_the_inbox_query_under_sqlites_historic_default():
    # agent, agent, one per capability, agent, cursor, page size
    assert MAX_CAPABILITIES + 5 <= 999
    # every capability card an agent may carry still fits
    assert MAX_CAPABILITIES >= MAX_SKILLS


@pytest.mark.parametrize("bad", ["code\treview", "code.review\n", "code\r.review", "x\x00y", "esc\x1b[31m", "nb\u00a0sp",
                                 "line\u2028sep", "zero\u200bwidth", ""])
def test_card_rejects_whitespace_and_control_characters(bad):
    with pytest.raises(ValidationError):
        AgentCard(name="odd", capabilities=[bad])


def test_card_keeps_ordinary_capability_names():
    card = AgentCard(name="fine", capabilities=["text.write", "code.review", "café.write", "data:csv", "code.review"],
                     skills=[SkillCard(id="text.write")])
    assert card.capabilities == ["café.write", "code.review", "data:csv", "text.write"]


def test_records_saved_before_the_rules_still_load(tmp_path):
    path = str(tmp_path / "old.db")
    store = Store(path)
    bus = Bus(store)
    old, _ = bus.register(AgentCard(name="old"))
    legacy = ["tab\there"] + caps(MAX_CAPABILITIES + 6)
    card = json.loads(AgentCard(name="old").model_dump_json())
    card["capabilities"] = legacy
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("UPDATE agents SET card=? WHERE id=?", (json.dumps(card), old.id))
            db.executemany("INSERT INTO capabilities(agent_id, capability) VALUES (?,?)", [(old.id, c) for c in legacy])
    loaded = store.get_agent(old.id)
    assert loaded is not None and len(loaded.capabilities) == MAX_CAPABILITIES + 7
    assert "tab\there" in loaded.capabilities
    assert [a.name for a in store.list_agents()] == ["old"]
