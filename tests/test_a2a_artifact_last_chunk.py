"""A2A artifact updates without lastChunk: the A2A spec makes the flag optional, so its absence means "as it stands"."""

from agentsmessenger.a2a_stream import Timeline


class FakeMessenger:
    def __init__(self):
        self.sent = []

    def reply(self, request, intent, payload, idempotency_key=None):
        self.sent.append((request["seq"], intent, payload["_a2a"]["kind"], idempotency_key))


def started():
    messenger = FakeMessenger()
    timeline = Timeline(messenger, {"seq": 7})
    timeline.ingest({"kind": "task", "id": "task-1", "status": {"state": "working"}})
    return messenger, timeline


def update(parts, **flags):
    return {"kind": "artifact-update", "taskId": "task-1", "artifact": {"artifactId": "answer", "parts": parts}, **flags}


def finish(timeline):
    timeline.ingest({"kind": "status-update", "taskId": "task-1", "status": {"state": "completed"}, "final": True})
    # A legacy peer's final snapshot may omit the artifact list; live artifacts must survive it.
    timeline.ingest({"kind": "task", "id": "task-1", "status": {"state": "completed"}}, confirmed=True)


def notices(messenger):
    return [kind for _, _, kind, _ in messenger.sent if kind == "task_artifact"]


def test_single_update_without_last_chunk_is_kept():
    messenger, timeline = started()
    timeline.ingest(update([{"kind": "text", "text": "the answer"}]))
    finish(timeline)
    assert timeline.snapshot()["artifacts"] == [{"artifactId": "answer", "parts": [{"kind": "text", "text": "the answer"}]}]
    assert notices(messenger) == ["task_artifact"]


def test_appends_without_last_chunk_extend_the_kept_artifact():
    messenger, timeline = started()
    timeline.ingest(update([{"kind": "text", "text": "first"}]))
    timeline.ingest(update([{"kind": "text", "text": "second"}], append=True))
    finish(timeline)
    parts = timeline.snapshot()["artifacts"][0]["parts"]
    assert [p["text"] for p in parts] == ["first", "second"]
    assert notices(messenger) == ["task_artifact"]


def test_explicit_last_chunk_false_still_waits_for_the_last_chunk():
    messenger, timeline = started()
    timeline.ingest(update([{"kind": "text", "text": "partial"}], lastChunk=False))
    assert not timeline.snapshot()["artifacts"]
    assert not notices(messenger)
    timeline.ingest(update([{"kind": "text", "text": " rest"}], append=True, lastChunk=True))
    assert [p["text"] for p in timeline.snapshot()["artifacts"][0]["parts"]] == ["partial", " rest"]
    assert notices(messenger) == ["task_artifact"]
