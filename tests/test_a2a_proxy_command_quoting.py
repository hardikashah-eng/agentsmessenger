"""The `amsg a2a-proxy` line we hand the owner must paste into a shell as exactly one command.

A remote agent's link often carries a query string (`?tenant=acme&v=1`). Unquoted, the shell cuts the
command at `&` and runs the proxy in the background against a truncated link, without --name or --url.
"""

import argparse
import shlex
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger import onboard, wizard
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
MESSENGER = "https://msg.example.com"
LINKS = [
    "https://agents.example.com/a2a?tenant=acme&v=1",
    "https://agents.example.com/a2a;v=2",
    "https://agents.example.com/my agent/a2a",
    "https://agents.example.com/a2a?q=$HOME",
    "https://agents.example.com/it's",
]


def _argv_in_bash(command: str, cwd) -> list[str]:
    """What a real shell passes to `amsg` when the owner pastes `command`."""
    script = 'amsg() { printf "%s\\n" "$@"; }\n' + command + "\nwait\n"
    out = subprocess.run(["bash", "--norc", "--noprofile", "-c", script], cwd=cwd, env={"PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=10, check=False)
    return out.stdout.splitlines()


@pytest.mark.parametrize("link", LINKS)
def test_command_splits_back_into_the_same_arguments(link):
    line = onboard.a2a_proxy_command(link, url=MESSENGER, name="research-desk")
    assert shlex.split(line) == ["amsg", "a2a-proxy", link, "--name", "research-desk", "--url", MESSENGER]


def test_plain_links_read_the_same_as_before():
    line = onboard.a2a_proxy_command("https://agents.example.com/research", url=MESSENGER, name="research-desk")
    assert line == f"amsg a2a-proxy https://agents.example.com/research --name research-desk --url {MESSENGER}"
    assert onboard.a2a_proxy_command("https://a.example.com", url=MESSENGER) == f"amsg a2a-proxy https://a.example.com --url {MESSENGER}"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("link", LINKS)
def test_amsg_add_prints_a_command_bash_runs_whole(link, capsys, tmp_path):
    args = argparse.Namespace(what=None, kind="a2a", remote=link, name="Research Desk", url=MESSENGER, yes=True)
    assert wizard.run_add(args, ask=lambda _: "") == 0
    line = next(x.strip() for x in capsys.readouterr().out.splitlines() if "a2a-proxy" in x)
    assert _argv_in_bash(line, tmp_path) == ["a2a-proxy", link, "--name", "research-desk", "--url", MESSENGER]


def test_viewer_onboard_endpoint_quotes_the_link(tmp_path):
    http = TestClient(create_app(Bus(Store(str(tmp_path / "db.sqlite"))), observer_token=OBS, tick_seconds=0))
    link = LINKS[0]
    r = http.post("/v1/observe/onboard", headers=H, json={"name": "far", "kind": "a2a", "skills": [], "remote_url": link})
    assert r.status_code == 200
    argv = shlex.split(r.json()["setup"]["command"])
    assert argv[:5] == ["amsg", "a2a-proxy", link, "--name", "far"] and argv[5] == "--url" and len(argv) == 7
