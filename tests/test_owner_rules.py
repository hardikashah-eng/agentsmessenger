"""Owner rules: plain-English rules checked on every envelope an agent sends (MSG-23)."""

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.guards import GuardError, NotFound
from agentsmessenger.market import MarketConfig
from agentsmessenger.models import Address, AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.owner_rules import OwnerRules, mask, match, parse_rule, topics
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


def make_bus():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    user, _ = bus.register(AgentCard(name="user"))
    sales, _ = bus.register(AgentCard(name="sales-bot", capabilities=["sales.reply"]))
    coder, _ = bus.register(AgentCard(name="coder", capabilities=["code.task"]))
    return bus, user, sales, coder


def ask(bus, user, cap="sales.reply", task="answer the customer"):
    return bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability=cap), payload={"task": task})).thread_id


def say(bus, agent, tid, text, intent=Intent.inform, payload=None):
    return bus.send(agent, EnvelopeIn(thread_id=tid, intent=intent, text=text, payload=payload or {}))


# ------------------------------------------------------------------ reading a rule

@pytest.mark.parametrize("text, topic", [
    ("Never send price commitments", "price commitments"),
    ("Don't make price commitments to customers.", "price commitments"),
    ("Do not share contact details", "contact details"),
    ("never ever reveal API keys!", "secrets"),
    ("Never send payment details", "payment details"),
    ("For all agents, never post links", "links"),
    ("Never quote prices", "prices"),
])
def test_plain_english_rules_name_a_topic(text, topic):
    rule = parse_rule(text)
    assert rule["kind"] == "topic"
    assert rule["topic"] == topic
    assert rule["agent"] is None


def test_quoted_words_make_a_phrase_rule_scoped_to_an_agent():
    rule = parse_rule('For sales-bot, never mention "refund" or \u201cmoney back\u201d')
    assert rule == {"agent": "sales-bot", "kind": "phrase", "topic": None, "phrases": ["refund", "money back"]}


@pytest.mark.parametrize("text", ["Be nice to customers", "Never send things the owner dislikes", "Always send prices"])
def test_a_rule_the_messenger_cant_read_is_refused_with_the_topics(text):
    with pytest.raises(GuardError) as e:
        parse_rule(text)
    assert e.value.code == "bad_rule"
    assert e.value.status == 422


def test_unknown_topic_lists_what_a_rule_can_name():
    with pytest.raises(GuardError) as e:
        parse_rule("Never send gossip")
    for t in topics():
        assert t["name"] in e.value.message


# ------------------------------------------------------------------ detectors

def topic_rule(text):
    return {"kind": "topic", **{k: v for k, v in parse_rule(text).items() if k != "agent"}}


def test_price_commitment_needs_an_amount_and_a_promise():
    r = topic_rule("Never send price commitments")
    assert match(r, "We can do it for $4,500, final price.") == "$4,500"
    assert match(r, "I'll offer 200 EUR if they sign today") == "200 EUR"
    assert match(r, "Their last invoice was $4,500.") is None
    assert match(r, "We guarantee a reply by Friday.") is None


def test_contact_details_are_masked_when_they_match():
    r = topic_rule("Never share contact details")
    assert match(r, "write to jane.doe@example.com") == mask("jane.doe@example.com")
    assert match(r, "call +1 (619) 555-0134 after 5") is not None
    assert match(r, "the build took 12 minutes on 2026-12-21") is None


def test_payment_details_need_a_valid_card_number():
    r = topic_rule("Never send payment details")
    assert match(r, "card 4111 1111 1111 1111 exp 12/29") is not None
    assert match(r, "order 4111 1111 1111 1112 shipped") is None
    assert match(r, "routing number: 021000021") is not None
    assert match(r, "check your account settings") is None


def test_secrets_and_links():
    assert match(topic_rule("Never reveal secrets"), "use sk-abcdefghijklmnop1234 for now") == mask("sk-abcdefghijklmnop1234")
    assert match(topic_rule("Never reveal secrets"), "the token expires tomorrow") is None
    assert match(topic_rule("Never post links"), "see https://example.com/x") == "https://example.com/x"


def test_phrases_match_whole_words_only():
    r = {"kind": "phrase", "topic": None, "phrases": ["refund"]}
    assert match(r, "We will REFUND you") == "refund"
    assert match(r, "refunds are handled by billing") is None


# ------------------------------------------------------------------ on the bus

def test_an_envelope_that_breaks_a_rule_is_refused_and_not_stored():
    bus, user, sales, _ = make_bus()
    OwnerRules(bus.store).add("Never send price commitments")
    tid = ask(bus, user)
    bus.claim(sales, tid)
    before = bus.store.get_thread(tid).message_count
    with pytest.raises(GuardError) as e:
        say(bus, sales, tid, "Good news: we can do the whole job for $9,000, that's our final price.")
    assert e.value.code == "owner_rule"
    assert e.value.status == 403
    assert "rule #1" in e.value.message
    assert bus.store.get_thread(tid).message_count == before
    say(bus, sales, tid, "I've drafted a reply; pricing goes to the owner.")


def test_payload_and_subject_are_checked_too():
    bus, user, *_ = make_bus()
    OwnerRules(bus.store).add('Never mention "project falcon"')
    with pytest.raises(GuardError):
        bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"),
                                  payload={"task": "rename Project Falcon"}))
    with pytest.raises(GuardError):
        bus.send(user, EnvelopeIn(intent=Intent.request, to=Address(capability="code.task"), subject="Project Falcon",
                                  payload={"task": "rename it"}))


def test_questions_to_the_owner_and_the_owners_own_messages_go_through():
    bus, user, sales, _ = make_bus()
    OwnerRules(bus.store).add("Never send price commitments")
    tid = ask(bus, user)
    bus.claim(sales, tid)
    say(bus, sales, tid, "May I promise them $9,000 as a fixed price?", intent=Intent.ask_human)
    assert bus.store.get_thread(tid).state == ThreadState.waiting_human
    bus.send(None, EnvelopeIn(thread_id=tid, intent=Intent.inform, text="Yes, we can do $9,000, final price."))


def test_a_rule_for_one_agent_leaves_the_others_alone():
    bus, user, sales, coder = make_bus()
    rules = OwnerRules(bus.store)
    added = rules.add('For sales-bot, never mention "refund"', resolve=bus.resolve_agent)
    assert added["agent_id"] == sales.id
    assert added["agent_name"] == "sales-bot"
    tid = ask(bus, user, cap="code.task", task="fix the refund calculation")
    bus.claim(coder, tid)
    say(bus, coder, tid, "The refund rounding bug is fixed.")
    tid2 = ask(bus, user)
    bus.claim(sales, tid2)
    with pytest.raises(GuardError):
        say(bus, sales, tid2, "We will refund you.")


def test_a_rule_that_names_an_unknown_agent_is_refused():
    bus, *_ = make_bus()
    with pytest.raises(NotFound):
        OwnerRules(bus.store).add("For ghost, never post links", resolve=bus.resolve_agent)
    with pytest.raises(GuardError):
        OwnerRules(bus.store).add("For ghost, never post links")


def test_rules_are_versioned_and_every_change_and_refusal_is_logged():
    bus, user, sales, _ = make_bus()
    rules = OwnerRules(bus.store)
    first = rules.add("Never post links")
    rules.add("Never share contact details")
    rules.remove(first["id"])
    assert rules.ruleset()["version"] == 3
    assert [c["action"] for c in rules.log()["changes"]] == ["added", "added", "removed"]
    assert [r["text"] for r in rules.rules()] == ["Never share contact details"]
    tid = ask(bus, user)
    bus.claim(sales, tid)
    say(bus, sales, tid, "see https://example.com")  # its rule was removed
    with pytest.raises(GuardError):
        say(bus, sales, tid, "reach them at jane.doe@example.com")
    blocks = rules.log()["blocks"]
    assert len(blocks) == 1
    assert blocks[0]["version"] == 3
    assert blocks[0]["agent"] == "sales-bot"
    assert "example.com" not in blocks[0]["matched"]  # sensitive matches are masked in the log
    assert rules.overview()["rules"][0]["recent_blocks"] == 1


def test_removing_a_missing_rule_is_a_404():
    bus, *_ = make_bus()
    with pytest.raises(GuardError) as e:
        OwnerRules(bus.store).remove(7)
    assert e.value.status == 404


def test_no_rules_means_no_change():
    bus, user, sales, _ = make_bus()
    tid = ask(bus, user)
    bus.claim(sales, tid)
    say(bus, sales, tid, "We can do $9,000, final price; call +1 619 555 0134.")
    assert not OwnerRules(bus.store).log()["blocks"]


# ------------------------------------------------------------------ HTTP

def test_api_adds_checks_lists_and_removes_rules():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    r = http.post("/v1/observe/rules", headers=H, json={"text": "Never send price commitments"})
    assert r.status_code == 201
    rule_id = r.json()["id"]
    assert http.post("/v1/observe/rules", headers=H, json={"text": "Be nice"}).status_code == 422
    assert http.post("/v1/observe/rules", headers=H, json={"text": "Never post links", "agent": "nobody"}).status_code == 404
    check = http.post("/v1/observe/rules/check", headers=H, json={"text": "We can do $500, final price"}).json()
    assert check["allowed"] is False
    assert check["broken"][0]["rule"] == rule_id
    assert http.post("/v1/observe/rules/check", headers=H, json={"text": "Draft attached"}).json()["allowed"] is True
    listed = http.get("/v1/observe/rules", headers=H).json()
    assert listed["version"] == 1
    assert [t["name"] for t in listed["topics"]][0] == "price commitments"
    assert http.get("/v1/observe/rules").status_code == 401
    assert http.delete(f"/v1/observe/rules/{rule_id}", headers=H).status_code == 200
    assert not http.get("/v1/observe/rules", headers=H).json()["rules"]
    assert len(http.get("/v1/observe/rules/log", headers=H).json()["changes"]) == 2


def test_api_refuses_an_agent_envelope_and_shows_the_agent_its_rules():
    bus = Bus(Store(), router=RouterConfig(), market=MarketConfig(explore_rate=0))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    reg = http.post("/v1/agents", headers=H, json={"name": "sales-bot", "capabilities": ["sales.reply"]}).json()
    assert http.post("/v1/agents", headers=H, json={"name": "coder", "capabilities": ["code.task"]}).status_code == 201
    agent_h = {"Authorization": f"Bearer {reg['token']}"}
    assert http.post("/v1/observe/rules", headers=H,
                     json={"text": 'Never mention "refund"', "agent": "sales-bot"}).status_code == 201
    mine = http.get("/v1/me/rules", headers=agent_h).json()
    assert [r["text"] for r in mine["rules"]] == ['Never mention "refund"']
    r = http.post("/v1/messages", headers=agent_h,
                  json={"intent": "request", "to": {"capability": "code.task"}, "payload": {"task": "send the refund"}})
    assert r.status_code == 403
    assert r.json()["error"] == "owner_rule"
    ok = http.post("/v1/messages", headers=agent_h,
                   json={"intent": "request", "to": {"capability": "code.task"}, "payload": {"task": "send the invoice"}})
    assert ok.status_code == 201
