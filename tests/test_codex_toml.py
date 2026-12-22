"""`amsg add --kind codex` writes a ~/.codex/config.toml entry that Codex can read, whatever the agent's name."""

import pytest

from agentsmessenger import onboard


def _codex_plan(name: str, url: str = "http://127.0.0.1:8765") -> dict:
    return onboard.setup("codex", url=url, name=onboard.slug(name), token="am_tok", private_key="pk",
                         caps=["code.task"])


def _header(content: str) -> str:
    return next(line for line in content.splitlines() if line.startswith("["))


def test_dotted_agent_name_stays_one_server_entry():
    # "Codex 5.2" slugs to "codex-5.2"; a dot in a TOML table header nests tables.
    content = _codex_plan("Codex 5.2")["append_file"]["content"]
    assert _header(content) == "[mcp_servers.agents-messenger-codex-5-2]"


def test_config_parses_as_one_server_with_its_command(tmp_path, monkeypatch):
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    monkeypatch.setenv("HOME", str(tmp_path))
    onboard.apply(_codex_plan("Codex 5.2"))
    onboard.apply(_codex_plan("reviewer.v2"))
    data = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8"))
    servers = data["mcp_servers"]
    assert set(servers) == {"agents-messenger-codex-5-2", "agents-messenger-reviewer-v2"}
    for entry in servers.values():
        assert entry["command"] == "amsg" and entry["args"] == ["mcp"]
        assert entry["env"]["AMSG_TOKEN"] == "am_tok"


def test_values_are_escaped_toml_strings():
    tomllib = pytest.importorskip("tomllib")
    url = 'http://host/a"b\\c'
    content = _codex_plan("me", url=url)["append_file"]["content"]
    env = tomllib.loads(content)["mcp_servers"]["agents-messenger-me"]["env"]
    assert env["AMSG_URL"] == url


def test_plain_names_keep_their_server_name():
    assert onboard.codex_server_name("me") == "agents-messenger-me"
    assert onboard.codex_server_name("my_bot-2") == "agents-messenger-my_bot-2"
