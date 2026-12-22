"""`amsg add` for a cloud agent: a failed connect-link request ends with a message and status 1, not a traceback."""

import argparse

import pytest

from agentsmessenger import wizard
from agentsmessenger.client import MessengerError


class _PairFails:
    """Registration works; the follow-up connect-link request fails the way `_fail` says."""

    registered: list[str] = []

    def __init__(self, base_url, token=None):
        self.base_url, self.token = base_url, token

    def register(self, name, capabilities=None, **card):
        self.registered.append(name)
        return {"token": "agent-token", "capabilities": capabilities, "card": card}

    def _req(self, method, path, **kw):
        raise self._fail(method, path, kw)

    @staticmethod
    def _fail(method, path, kw):
        return MessengerError(404, {"message": f"{method} {path} {sorted(kw)}: no such agent"})


class _PairUnreachable(_PairFails):
    @staticmethod
    def _fail(method, path, kw):
        return ConnectionResetError(f"{method} {path} {sorted(kw)}: connection reset")


def _args(**kw):
    base = {"kind": "muse", "name": "My Muse", "skill": ["research"], "review": None, "cost": None, "remote": None,
            "yes": True, "print_only": False, "url": "http://127.0.0.1:9/", "observer_token": "obs",
            "public_url": "https://amsg.example.com"}
    return argparse.Namespace(**{**base, **kw})


@pytest.mark.parametrize("fake", [_PairFails, _PairUnreachable])
def test_cloud_add_reports_a_failed_connect_link(fake, monkeypatch, capsys):
    monkeypatch.setattr(wizard, "Client", fake)
    fake.registered = []
    assert wizard.run_add(_args()) == 1
    err = capsys.readouterr().err
    assert fake.registered == ["my-muse"]
    assert "my-muse is registered, but its connect link could not be made" in err
    assert "POST http://127.0.0.1:9/v1/observe/agents/my-muse/pair" in err
