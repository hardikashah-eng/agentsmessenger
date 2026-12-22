"""Adding the same Codex agent twice replaces its ~/.codex/config.toml entry instead of repeating the table."""

import importlib
import importlib.util

import pytest

from agentsmessenger import onboard

HEADER = "[mcp_servers.agents-messenger-me]"


@pytest.fixture(name="config")
def config_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path / ".codex" / "config.toml"


def _plan(token: str) -> dict:
    return onboard.setup("codex", url="http://127.0.0.1:8765", name="me", token=token, private_key="pk",
                         caps=["code.task"])


def _parse(text: str) -> dict | None:
    """Parse with tomllib where it exists (Python 3.11+); 3.10 relies on the header counts instead."""
    if importlib.util.find_spec("tomllib") is None:
        return None
    return importlib.import_module("tomllib").loads(text)


def test_readding_replaces_the_table(config):
    config.parent.mkdir(parents=True)
    config.write_text('model = "o3"\n\n[mcp_servers.other]\ncommand = "x"\n', encoding="utf-8")
    onboard.apply(_plan("am_first"))
    done = onboard.apply(_plan("am_second"))
    text = config.read_text(encoding="utf-8")
    assert text.count(HEADER) == 1
    assert "am_first" not in text and "am_second" in text
    assert "[mcp_servers.other]" in text and 'model = "o3"' in text
    assert config.with_suffix(".toml.bak").read_text(encoding="utf-8").count("am_first") == 1
    assert done == [f"replaced the old entry in {config} (backup: .bak)"]
    data = _parse(text)
    if data is not None:
        assert data["model"] == "o3"
        assert data["mcp_servers"]["agents-messenger-me"]["env"]["AMSG_TOKEN"] == "am_second"
        assert data["mcp_servers"]["other"]["command"] == "x"


def test_replaces_a_block_in_the_middle_and_its_sub_tables(config):
    config.parent.mkdir(parents=True)
    config.write_text(
        "[mcp_servers.agents-messenger-me]\ncommand = \"amsg\"\n\n"
        "[mcp_servers.agents-messenger-me.env]\nAMSG_TOKEN = \"am_old\"\n\n"
        "[ mcp_servers . later ]\ncommand = \"y\"\n", encoding="utf-8")
    onboard.apply(_plan("am_new"))
    text = config.read_text(encoding="utf-8")
    assert "am_old" not in text and text.count(HEADER) == 1
    assert "[ mcp_servers . later ]\ncommand = \"y\"\n" in text
    data = _parse(text)
    if data is not None:
        assert set(data["mcp_servers"]) == {"agents-messenger-me", "later"}


def test_repeated_adds_keep_the_file_stable(config):
    for token in ("am_1", "am_2", "am_3"):
        onboard.apply(_plan(token))
    first = config.read_text(encoding="utf-8")
    onboard.apply(_plan("am_3"))
    assert config.read_text(encoding="utf-8") == first
    assert first.count(HEADER) == 1


def test_first_add_still_appends(config):
    assert onboard.apply(_plan("am_tok")) == [f"appended to {config}"]
    assert config.read_text(encoding="utf-8").count(HEADER) == 1
    assert not config.with_suffix(".toml.bak").exists()
