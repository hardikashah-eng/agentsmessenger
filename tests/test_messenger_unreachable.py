"""A messenger that can't be reached raises one error that is both an OSError and an httpx.TransportError.

httpx's own ConnectError is not an OSError, so `except OSError` in `amsg add` never fired and a
stopped server printed a traceback instead of "Is `amsg serve` running?"."""

import argparse

import httpx
import pytest

from agentsmessenger import cli, wizard
from agentsmessenger import client as client_mod
from agentsmessenger.client import Client, MessengerError, MessengerUnreachable

URL = "http://amsg.test"
REAL_CLIENT = Client


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno 111] Connection refused", request=request)


def _down(url: str = URL, token: str | None = None, **kw) -> Client:
    return REAL_CLIENT(url, token, http=httpx.Client(transport=httpx.MockTransport(_refuse), base_url=url), **kw)


class _Dropped(httpx.SyncByteStream):
    """An event stream that sends one line, then loses the connection."""

    def __iter__(self):
        yield b"event: delivery\n"
        raise httpx.ReadError("peer closed connection")


def test_a_refused_connection_is_an_oserror_and_still_an_httpx_error():
    with pytest.raises(OSError) as caught:
        _down().find()
    err = caught.value
    assert isinstance(err, MessengerUnreachable) and isinstance(err, ConnectionError)
    assert isinstance(err, httpx.TransportError)  # code that caught httpx's errors keeps working
    assert not isinstance(err, MessengerError)  # not an answer from the server: no status to act on
    assert isinstance(err.__cause__, httpx.ConnectError)
    assert str(err) == "ConnectError: [Errno 111] Connection refused"


def test_a_stream_that_drops_mid_way_raises_the_same_error():
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Dropped(), request=request)

    c = REAL_CLIENT(URL, "t", http=httpx.Client(transport=httpx.MockTransport(answer), base_url=URL))
    with pytest.raises(MessengerUnreachable) as caught:
        list(c.events())
    assert isinstance(caught.value.__cause__, httpx.ReadError)


def test_answers_from_the_server_are_still_messenger_errors():
    def busy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "restarting"}, request=request)

    c = REAL_CLIENT(URL, http=httpx.Client(transport=httpx.MockTransport(busy), base_url=URL))
    with pytest.raises(MessengerError) as caught:
        c.me()
    assert caught.value.status == 503 and not isinstance(caught.value, OSError)


def _args(**kw):
    base = {"kind": "claude-bot", "name": "helper", "skill": ["coding"], "review": False, "cost": None, "remote": None,
            "what": None, "yes": True, "print_only": True, "url": URL, "public_url": None, "observer_token": "obs"}
    return argparse.Namespace(**{**base, **kw})


def test_amsg_add_says_the_server_is_down_instead_of_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(wizard, "Client", _down)
    assert wizard.run_add(_args()) == 1
    err = capsys.readouterr().err
    assert f"Could not reach the messenger at {URL}" in err and "Is `amsg serve` running?" in err


def test_amsg_add_by_name_carries_on_when_the_name_check_cannot_connect(monkeypatch, capsys):
    monkeypatch.setattr(wizard, "Client", _down)
    a = _args(kind=None, name=None, skill=None, what="sam on chatgpt")
    assert wizard._quick(a) and a.name == "sam-chatgpt"  # pylint: disable=protected-access  # the step that checks taken names
    assert "Found: ChatGPT for sam" in capsys.readouterr().out


def test_amsg_register_reports_an_unreachable_messenger(monkeypatch, capsys):
    monkeypatch.setattr(client_mod, "Client", _down)
    assert cli.main(["register", "helper", "--url", URL, "--observer-token", "obs"]) == 1
    assert "error: ConnectError" in capsys.readouterr().err
