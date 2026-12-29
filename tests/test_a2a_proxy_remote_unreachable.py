"""`amsg a2a-proxy` says the remote A2A agent can't be read in one line, instead of a traceback.

The remote card was fetched before the command's try block, so a refused connection, a missing card
or a card that isn't JSON crashed the command. Nothing may be registered on the messenger then."""

import httpx
import pytest

from agentsmessenger import a2a, cli
from agentsmessenger import client as client_mod
from agentsmessenger.a2a import A2AClient

REMOTE = "http://remote.test/a2a"


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno 111] Connection refused", request=request)


def _no_card(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"detail": "not found"}, request=request)


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>sign in</html>", request=request)


class _NoMessenger:
    """Fails the test if the command goes on to talk to the messenger."""

    def __init__(self, *_args, **_kw) -> None:
        raise AssertionError("the proxy must not reach the messenger when the remote card can't be read")


@pytest.mark.parametrize(("answer", "expected"), [
    (_refuse, "ConnectError: [Errno 111] Connection refused"),
    (_no_card, f"RuntimeError: no agent card at {REMOTE}"),
    (_not_json, f"RuntimeError: no agent card at {REMOTE}"),
])
def test_a2a_proxy_reports_an_unreadable_remote_card_without_a_traceback(monkeypatch, capsys, answer, expected):
    def remote_client(url, token=None):
        return A2AClient(url, token, http=httpx.Client(transport=httpx.MockTransport(answer)))

    monkeypatch.setattr(a2a, "A2AClient", remote_client)
    monkeypatch.setattr(client_mod, "Client", _NoMessenger)
    assert cli.main(["a2a-proxy", REMOTE, "--url", "http://amsg.test", "--observer-token", "obs"]) == 1
    err = capsys.readouterr().err
    assert f"error reading the remote agent's card from {REMOTE}: " in err and expected in err
