"""A2AClient.card() treats a well-known 200 whose body is not a JSON object as "no card here"."""

import httpx
import pytest

from agentsmessenger.a2a import A2AClient

PEER = "https://peer.example.test/a2a"
CARD = {"name": "peer", "capabilities": {"streaming": True},
        "supportedInterfaces": [{"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]}


def _client(handler):
    return A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("body", [[1, 2], ["agent-card"], "hello", 42, True])
def test_non_object_card_raises_no_card_error(body):
    seen = []

    def peer(req):
        seen.append(req.url.path)
        return httpx.Response(200, json=body)

    with pytest.raises(RuntimeError, match="no agent card"):
        _client(peer).card()
    assert len(seen) == 4  # every well-known path was tried before giving up


def test_non_json_card_raises_no_card_error():
    def peer(_req):
        return httpx.Response(200, text="<html>not a card</html>", headers={"content-type": "text/html"})

    with pytest.raises(RuntimeError, match="no agent card"):
        _client(peer).card()


def test_bad_body_on_first_path_falls_through_to_a_real_card():
    def peer(req):
        if req.url.path == "/a2a/.well-known/agent-card.json":
            return httpx.Response(200, json=["not", "a", "card"])
        if req.url.path == "/a2a/.well-known/agent.json":
            return httpx.Response(200, json=CARD)
        return httpx.Response(404)

    remote = _client(peer)
    assert remote.card() == CARD
    assert remote.streaming is True
    assert remote.version == "1.0"
