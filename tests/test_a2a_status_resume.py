"""A remote task that resumes after input-required or auth-required must post the resumed state again."""

from agentsmessenger.a2a import A2AProxy
from agentsmessenger.a2a_stream import Timeline


class _Messenger:
    """Records inform posts and, like the server, drops a repeated idempotency key."""

    def __init__(self):
        self.keys = []
        self.posts = []

    def reply(self, request, intent, payload, idempotency_key=None):
        assert intent == "inform" and request["seq"] == 7
        if idempotency_key in self.keys:
            return
        self.keys.append(idempotency_key)
        self.posts.append(payload["_a2a"])

    def states(self):
        return [p["state"] for p in self.posts if p["kind"] == "task_status"]


class _Remote:
    """A peer whose task store answers GetTask from a script and streams one resubscription."""

    def __init__(self, lookups, subscription):
        self.lookups = list(lookups)
        self.subscription = subscription
        self.calls = []

    def get(self, task_id):
        self.calls.append("get")
        return _task(task_id, self.lookups.pop(0))

    def subscribe(self, task_id):
        self.calls.append("subscribe")
        return iter([_update(task_id, state) for state in self.subscription])


def _update(task_id, state):
    return {"kind": "status-update", "taskId": task_id, "status": {"state": state}}


def _task(task_id, state):
    return {"id": task_id, "kind": "task", "status": {"state": state}}


def _feed(timeline, *states, confirmed=False):
    for state in states:
        timeline.ingest(_task("t1", state) if confirmed else _update("t1", state), confirmed=confirmed)


def test_working_after_input_required_is_posted_again():
    messenger = _Messenger()
    timeline = Timeline(messenger, {"seq": 7})
    _feed(timeline, "working", "input-required", "working", "completed")
    assert messenger.states() == ["working", "input-required", "working", "completed"]


def test_out_of_band_auth_resume_seen_by_lookup_is_posted():
    messenger = _Messenger()
    timeline = Timeline(messenger, {"seq": 7})
    _feed(timeline, "working", "auth-required")
    _feed(timeline, "working", confirmed=True)  # The user authorized out of band; the task resumed.
    assert messenger.states() == ["working", "auth-required", "working"]


def test_proxy_reconcile_posts_the_resumed_state():
    messenger = _Messenger()
    timeline = Timeline(messenger, {"seq": 7})
    _feed(timeline, "working", "auth-required")
    remote = _Remote(["working", "completed"], ["working", "completed"])
    proxy = A2AProxy(messenger, remote, poll_seconds=0)
    proxy._reconcile_stream(timeline)  # pylint: disable=protected-access  # the repair loop is the unit under test
    assert remote.calls == ["get", "subscribe", "get"]
    assert messenger.states() == ["working", "auth-required", "working", "completed"]


def test_replayed_frames_and_polls_of_one_state_post_once():
    messenger = _Messenger()
    timeline = Timeline(messenger, {"seq": 7})
    _feed(timeline, "working", "working")
    _feed(timeline, "working", "working", confirmed=True)
    _feed(timeline, "working")
    assert messenger.states() == ["working"]


def test_store_lagging_a_finished_stream_does_not_repost():
    messenger = _Messenger()
    timeline = Timeline(messenger, {"seq": 7})
    _feed(timeline, "working", "completed")
    _feed(timeline, "working", confirmed=True)  # The task store has not caught up with the stream yet.
    _feed(timeline, "completed")
    assert messenger.states() == ["working", "completed"]


def test_restarted_handler_dedups_its_first_snapshot_against_the_journal():
    messenger = _Messenger()
    _feed(Timeline(messenger, {"seq": 7}), "working", "input-required", "working")
    restarted = Timeline(messenger, {"seq": 7}, "t1")
    _feed(restarted, "working", confirmed=True)
    assert messenger.states() == ["working", "input-required", "working"]


def test_keys_are_deterministic_for_the_same_history():
    first, second = _Messenger(), _Messenger()
    for messenger in (first, second):
        _feed(Timeline(messenger, {"seq": 7}), "submitted", "working", "input-required", "working", "input-required")
    assert first.keys == second.keys
    assert len(set(first.keys)) == len(first.keys) == 6
