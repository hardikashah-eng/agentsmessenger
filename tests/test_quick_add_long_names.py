"""Quick add picks a free name even when the agent's own name is already as long as a name can be."""

import re
import threading

from agentsmessenger.quick_add import resolve

NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")  # AgentRecord.name's pattern
LONG_CARD = {"name": "Quarterly Revenue Forecasting And Reconciliation Assistant For Finance Teams",
             "skills": [{"id": "forecast", "name": "Forecast", "tags": ["data"]}]}


def serve(card):
    """A fetch that answers every Agent Card address with the same card."""
    return lambda url: card if url.endswith("agent-card.json") else None


def resolve_soon(text, taken, fetch):
    """resolve() in a worker thread, so a name search that never ends fails the test instead of hanging it."""
    out = {}
    worker = threading.Thread(target=lambda: out.update(resolve(text, taken=taken, fetch=fetch)), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "resolve() never finished: the free-name search looped"
    return out


def test_a_second_agent_with_a_64_character_name_gets_a_numbered_name():
    fetch = serve(LONG_CARD)
    first = resolve_soon("https://agents.example.com/forecast", set(), fetch)
    assert first["ok"] and len(first["name"]) == 64

    taken = {first["name"]}
    second = resolve_soon("https://agents.example.com/forecast", set(taken), fetch)
    assert second["ok"] and second["name"] not in taken
    assert second["name"].endswith("-2") and len(second["name"]) == 64 and NAME.match(second["name"])

    taken.add(second["name"])
    third = resolve_soon("https://agents.example.com/forecast", set(taken), fetch)
    assert third["name"] not in taken and third["name"].endswith("-3") and len(third["name"]) <= 64


def test_numbered_names_keep_their_number_near_the_limit():
    # A 63-character name used to become itself plus a bare "-": the number was cut off.
    card = {**LONG_CARD, "name": "a" * 63}
    second = resolve_soon("https://agents.example.com/a", {"a" * 63}, serve(card))
    assert second["name"] == "a" * 62 + "-2"
    third = resolve_soon("https://agents.example.com/a", {"a" * 63, "a" * 62 + "-2"}, serve(card))
    assert third["name"] == "a" * 62 + "-3"


def test_a_cut_never_leaves_a_dash_before_the_number():
    card = {**LONG_CARD, "name": "b" * 61 + "-cc"}
    second = resolve_soon("https://agents.example.com/b", {"b" * 61 + "-cc"}, serve(card))
    assert second["name"] == "b" * 61 + "-2"


def test_many_numbered_names_stay_distinct_and_valid():
    fetch = serve(LONG_CARD)
    taken: set[str] = set()
    for _ in range(12):
        name = resolve_soon("https://agents.example.com/forecast", set(taken), fetch)["name"]
        assert name not in taken and len(name) <= 64 and NAME.match(name)
        taken.add(name)


def test_short_names_are_numbered_as_before():
    assert resolve_soon("chatgpt", {"my-chatgpt", "my-chatgpt-2"}, None)["name"] == "my-chatgpt-3"
    card = {**LONG_CARD, "name": "Research Desk"}
    assert resolve_soon("https://agents.example.com/r", {"research-desk"}, serve(card))["name"] == "research-desk-2"
