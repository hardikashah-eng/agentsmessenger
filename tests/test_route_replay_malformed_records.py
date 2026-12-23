"""A malformed recording must fail as a clear `route replay:` error, not a traceback."""

import json
import sqlite3
import subprocess
import sys

import pytest

from agentsmessenger import Bus, Store
from agentsmessenger.models import Address, AgentCard, EnvelopeIn
from agentsmessenger.route_replay import load_routes


def _recording(tmp_path, edit_note=None, edit_thread=None):
    path = tmp_path / "recorded.db"
    bus = Bus(Store(str(path)), seed=2)
    worker, _ = bus.register(AgentCard(name="worker", capabilities=["research"], cost_hint_usd=1))
    env = bus.send(None, EnvelopeIn(intent="request", to=Address(capability="research")))
    bus.claim(worker, env.thread_id)
    with sqlite3.connect(path) as db:
        seq, data = db.execute("SELECT seq, data FROM messages WHERE sender='system'"
                               " AND json_extract(data, '$.payload.event')='routed'").fetchone()
        note = json.loads(data)
        if edit_note:
            edit_note(note)
        db.execute("UPDATE messages SET data=? WHERE seq=?", (json.dumps(note), seq))
        if edit_thread:
            thread = json.loads(db.execute("SELECT data FROM threads WHERE id=?", (env.thread_id,)).fetchone()[0])
            edit_thread(thread)
            db.execute("UPDATE threads SET data=? WHERE id=?", (json.dumps(thread), env.thread_id))
    return path


def _offset_free(note):
    note["created_at"] = note["created_at"].removesuffix("Z").split("+")[0]


def _no_agent(note):
    note["payload"]["candidates"] = [{"name": "unnamed"}]


def _number_time(note):
    note["created_at"] = 1700000000


def _string_routing(thread):
    thread["routing"] = "first"


@pytest.mark.parametrize("edit_note,edit_thread,message", [
    (_offset_free, None, "UTC offset"),
    (_no_agent, None, "string agent"),
    (_number_time, None, "ISO-8601"),
    (None, _string_routing, "malformed thread"),
])
def test_malformed_recording_is_a_value_error(tmp_path, edit_note, edit_thread, message):
    path = _recording(tmp_path, edit_note, edit_thread)
    with pytest.raises(ValueError, match=message):
        load_routes(str(path))


def test_cli_reports_a_mixed_timestamp_recording_without_a_traceback(tmp_path):
    path = _recording(tmp_path, _offset_free)
    done = subprocess.run([sys.executable, "-m", "agentsmessenger.cli", "route-replay", "--db", str(path)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 2
    assert done.stderr.startswith("route replay: ")
    assert "Traceback" not in done.stderr


def test_well_formed_recording_still_loads(tmp_path):
    rows = load_routes(str(_recording(tmp_path)))
    assert len(rows) == 1
    assert next(iter(rows[0]["outcomes"].values()))["pickup_s"] >= 0
