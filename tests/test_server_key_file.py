"""The server's signing key file: private from the moment it exists, and never replaced once written."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import os
import stat
import threading
from pathlib import Path

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent
from agentsmessenger.signing import ServerSigner, generate_keypair, public_from_private, verify_stored


@pytest.fixture
def key_path(tmp_path, monkeypatch):
    """A key file path, with the usual umask (files readable by everyone unless made otherwise)."""
    if os.name != "posix":
        pytest.skip("file modes and umask are POSIX")
    monkeypatch.delenv("AMSG_SERVER_KEY", raising=False)
    old = os.umask(0o022)
    yield tmp_path / "server.key"
    os.umask(old)


def others_can_read(path: Path) -> bool:
    return bool(stat.S_IMODE(path.stat().st_mode) & 0o077)


def test_the_key_is_never_on_disk_readable_by_others(key_path, monkeypatch):
    leaks = []
    real_chmod = Path.chmod

    def spying_chmod(self, mode, **kwargs):
        if self.read_text(encoding="utf-8") and others_can_read(self):
            leaks.append(oct(stat.S_IMODE(self.stat().st_mode)))
        return real_chmod(self, mode, **kwargs)

    monkeypatch.setattr(Path, "chmod", spying_chmod)
    ServerSigner(key_file=str(key_path))
    assert not leaks, f"the key was written while the file mode was {leaks[0]}"
    assert not others_can_read(key_path)


def test_the_key_stays_private_where_chmod_fails(key_path, monkeypatch):
    def failing_chmod(*_args, **_kwargs):
        raise OSError("chmod not supported here")

    monkeypatch.setattr(Path, "chmod", failing_chmod)
    monkeypatch.setattr(os, "chmod", failing_chmod)
    signer = ServerSigner(key_file=str(key_path))
    assert not others_can_read(key_path)
    assert public_from_private(key_path.read_text(encoding="utf-8").strip()) == signer.public_key


def test_a_restart_reuses_the_saved_key(key_path):
    first = ServerSigner(key_file=str(key_path))
    assert ServerSigner(key_file=str(key_path)).public_key == first.public_key


def test_a_second_process_starting_at_once_does_not_replace_the_key(key_path, monkeypatch):
    """Two servers start together: the first creates the key file and signs with it; the second checked for
    the file just before it appeared. Messages the first one signed must still verify after a restart."""
    first = ServerSigner(key_file=str(key_path))
    bus = Bus(Store(), signer=first)
    user, _ = bus.register(AgentCard(name="user"))
    bus.register(AgentCard(name="peer", capabilities=["chat"]))
    env = bus.send(user, EnvelopeIn(to={"agent": "peer"}, intent=Intent.inform, text="hello"))

    real_exists = Path.exists
    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", lambda self, **kw: False if self == key_path else real_exists(self, **kw))
        second = ServerSigner(key_file=str(key_path))

    assert second.public_key == first.public_key
    restarted = ServerSigner(key_file=str(key_path))
    assert verify_stored(env, restarted.public_key)


def test_a_key_file_another_process_is_still_writing_is_waited_for(key_path):
    """The other process has created the file but not written the key yet: read its key, don't make a throwaway one."""
    key_path.touch(mode=0o600)
    key, _ = generate_keypair()
    writer = threading.Timer(0.1, key_path.write_text, args=(key,), kwargs={"encoding": "utf-8"})
    writer.start()
    try:
        signer = ServerSigner(key_file=str(key_path))
    finally:
        writer.join()
    assert signer.public_key == public_from_private(key)
