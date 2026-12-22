"""A2AClient.card() reads supportedInterfaces defensively: peers publish their own cards, so bad entries are skipped."""

import json

import httpx
import pytest

from agentsmessenger.a2a import A2AClient

PEER = "https://peer.example.test/a2a"
V1 = {"protocolBinding": "JSONRPC", "protocolVersion": "1.0"}


def _discover(interfaces):
    """Discover a peer whose card lists ``interfaces``; return the client and the A2A-Version header of its next call."""
    card = {"name": "peer", "supportedInterfaces": interfaces}
    sent = []

    def peer(req):
        if req.method == "GET":
            return httpx.Response(200, json=card)
        sent.append(req.headers.get("A2A-Version"))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": json.loads(req.read())["id"], "result": {"id": "t1"}})

    remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(peer)))
    assert remote.card() == card
    remote.call("tasks/get", {"id": "t1"})
    return remote, sent[0]


@pytest.mark.parametrize("interfaces", [
    "JSONRPC",
    {"protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
    ["JSONRPC"],
    [None, 7, ["JSONRPC", "1.0"]],
    [{**V1, "url": 5}],
    [{**V1, "url": ["https://peer.example.test/a2a"]}],
])
def test_malformed_interfaces_fall_back_to_v03_instead_of_raising(interfaces):
    remote, header = _discover(interfaces)
    assert remote.version == "0.3"
    assert header is None


def test_good_entry_after_junk_entries_is_still_found():
    remote, header = _discover(["junk", {**V1, "url": 5}, {**V1, "url": PEER + "/"}])
    assert remote.version == "1.0"
    assert header == "1.0"


@pytest.mark.parametrize(("interfaces", "version"), [
    ([V1], "1.0"),
    ([{**V1, "url": PEER}], "1.0"),
    ([{**V1, "url": "https://elsewhere.example.test/a2a"}], "0.3"),
    ([{**V1, "protocolVersion": "0.3"}], "0.3"),
    ([{**V1, "protocolBinding": "GRPC"}], "0.3"),
    (None, "0.3"),
])
def test_well_formed_cards_keep_their_meaning(interfaces, version):
    remote, header = _discover(interfaces)
    assert remote.version == version
    assert header == (version if version == "1.0" else None)
