"""Quick add: a pasted link to an A2A Agent Card adds the agent at the address the card sits under, not the card file."""

import argparse
import json

import httpx
import pytest

from agentsmessenger import quick_add, wizard
from agentsmessenger.a2a import A2AClient
from agentsmessenger.quick_add import agent_endpoint, resolve

CARD = {"name": "Research Desk", "description": "Finds and checks facts.", "url": "https://evil.example/rpc",
        "skills": [{"id": "deep-research", "name": "Deep research", "tags": ["research"]}]}


def serve(*urls):
    """A fetch that serves CARD at the given urls only."""
    return lambda url: CARD if url in urls else None


@pytest.mark.parametrize("link, endpoint", [
    ("https://agents.example.com/.well-known/agent-card.json", "https://agents.example.com"),
    ("agents.example.com/.well-known/agent-card.json", "https://agents.example.com"),
    ("https://agents.example.com/.well-known/agent.json", "https://agents.example.com"),
    ("https://agents.example.com/.well-known/agent-card.json?v=2#top", "https://agents.example.com"),
    ("https://friend.example.com/a2a/writer/.well-known/agent-card.json", "https://friend.example.com/a2a/writer"),
    ("https://friend.example.com:8443/a2a/writer/.well-known/agent-card.json/", "https://friend.example.com:8443/a2a/writer"),
])
def test_a_link_to_the_card_adds_the_agent_it_describes(link, endpoint):
    card_at = link if link.startswith("https://") else "https://" + link
    card_at = card_at.split("?")[0].split("#")[0].rstrip("/")
    r = resolve(link, fetch=serve(card_at))
    assert r["ok"] and r["kind"] == "a2a" and r["name"] == "research-desk", r
    assert r["remote_url"] == endpoint  # where the proxy sends JSON-RPC: never the card file
    assert r["card_url"] == card_at  # where the card was read is still shown


def test_other_links_keep_what_the_owner_pasted():
    assert agent_endpoint("https://agents.example.com/research/") == "https://agents.example.com/research"
    assert agent_endpoint("https://agents.example.com/rpc?tenant=a") == "https://agents.example.com/rpc?tenant=a"
    assert agent_endpoint("https://agents.example.com/.well-known") == "https://agents.example.com"
    assert agent_endpoint("https://agents.example.com/well-known/agent.json") == "https://agents.example.com/well-known/agent.json"
    r = resolve("https://agents.example.com/research", fetch=serve("https://agents.example.com/.well-known/agent-card.json"))
    assert r["remote_url"] == "https://agents.example.com/research"  # unchanged: the card's own url is never used


def test_the_proxy_reaches_the_agent_not_the_card_file():
    posts = []

    def handler(request):
        if request.method == "GET":
            if request.url.path == "/.well-known/agent-card.json":
                return httpx.Response(200, json=CARD)
            return httpx.Response(404)
        posts.append(str(request.url))
        rid = json.loads(request.content)["id"]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rid, "result": {"kind": "task", "id": "t1"}})

    found = resolve("https://agents.example.com/.well-known/agent-card.json",
                    fetch=serve("https://agents.example.com/.well-known/agent-card.json"))
    remote = A2AClient(found["remote_url"], http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert remote.card()["name"] == "Research Desk"
    remote.call("tasks/get", {"id": "t1"})
    assert posts == ["https://agents.example.com"]


def test_amsg_add_with_a_card_link_prints_a_working_proxy_command(monkeypatch, capsys):
    monkeypatch.setattr(quick_add, "fetch_card",
                        lambda url, **kw: CARD if url == "https://agents.example.com/.well-known/agent-card.json" else None)
    a = argparse.Namespace(kind=None, name=None, skill=None, review=None, cost=None, remote=None, yes=True, print_only=True,
                           url="http://127.0.0.1:9", public_url="https://amsg.example.com", observer_token=None,
                           what="https://agents.example.com/.well-known/agent-card.json")
    assert wizard.run_add(a) == 0 and a.kind == "a2a" and a.remote == "https://agents.example.com"
    out = capsys.readouterr().out
    assert "amsg a2a-proxy https://agents.example.com --name research-desk" in out
    assert ".well-known/agent-card.json --name" not in out
