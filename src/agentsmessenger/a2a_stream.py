"""Normalize A2A JSON-RPC stream frames and make task reconciliation idempotent."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from typing import Any

STOP_STATES = {"completed", "failed", "canceled", "rejected", "input-required", "auth-required"}
# Terminal A2A states never resume. A later non-terminal state is a task store lagging the stream.
TERMINAL_STATES = {"completed", "failed", "canceled", "rejected"}


def status_name(status: dict[str, Any]) -> str:
    return str(status.get("state", "")).removeprefix("TASK_STATE_").lower().replace("_", "-")


def rpc_result(body: dict[str, Any], request_id: str) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or body.get("id") != request_id:
        raise ValueError("unexpected A2A JSON-RPC response")
    if "error" in body:
        # Peers write their own error member. A non-object one is still an RPC error, and its text is never echoed.
        error = body["error"]
        code = error.get("code") if isinstance(error, dict) else "(malformed error member)"
        raise RuntimeError(f"A2A RPC error {code}")
    result = body.get("result")
    if not isinstance(result, dict):
        raise ValueError("A2A result is not an object")
    return result


def frames(lines: Iterable[str], request_id: str) -> Iterator[dict[str, Any]]:
    data: list[str] = []
    size = 0
    for line in lines:
        if not line:
            if data:
                yield rpc_result(json.loads("\n".join(data)), request_id)
                data, size = [], 0
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
            size += len(line)
            if size > 1_048_576:
                raise ValueError("A2A event exceeds 1 MiB")
    # A partial SSE frame must never be published as a finished artifact or state.


def kind_value(value: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    for key, kind in (("task", "task"), ("message", "message"), ("statusUpdate", "status-update"),
                      ("artifactUpdate", "artifact-update")):
        if isinstance(value.get(key), dict):
            return kind, value[key]
    if "kind" in value:
        return value["kind"], value
    if isinstance(value.get("taskId"), str) and isinstance(value.get("artifact"), dict):
        # Older peers emit flat v0.3 artifacts without the discriminator.
        return "artifact-update", value
    return ("task" if "status" in value and "id" in value else ""), value


def event_key(seq: int, task_id: str, kind: str, key: str) -> str:
    digest = hashlib.sha256(json.dumps((seq, task_id, kind, key), ensure_ascii=True).encode()).hexdigest()
    return f"a2a:{digest}"


class Timeline:
    """One request and remote task, with deterministic envelope keys across reconnects."""

    def __init__(self, messenger: Any, request: dict[str, Any], task_id: str | None = None) -> None:
        self.messenger = messenger
        self.request = request
        self.task_id = task_id
        self.status: dict[str, Any] = {}
        self.artifacts: dict[str, dict[str, Any]] = {}
        self._chunks: dict[str, list[Any]] = {}
        self._sent: set[str] = set()
        self._state_visits: dict[str, int] = {}

    def post(self, kind: str, identity: str, data: dict[str, Any]) -> None:
        if not self.task_id:
            raise ValueError("A2A update has no task id")
        key = event_key(self.request["seq"], self.task_id, kind, identity)
        if key in self._sent:
            return
        self.messenger.reply(self.request, "inform", {"_a2a": {"kind": kind, "task_id": self.task_id, **data}},
                             idempotency_key=key)
        self._sent.add(key)

    def ingest(self, value: dict[str, Any], *, confirmed: bool = False) -> None:
        kind, event = kind_value(value)
        task_id = event.get("id") if kind == "task" else event.get("taskId")
        if not isinstance(task_id, str) or not task_id or len(task_id) > 512:
            raise ValueError("A2A event is missing task identity")
        if self.task_id and task_id != self.task_id:
            raise ValueError("A2A update refers to another task")
        if not self.task_id:
            self.task_id = task_id
            self.post("task_started", task_id, {})
        if confirmed and kind != "task":
            raise ValueError("A2A lookup did not return a task snapshot")
        if kind == "task":
            self._chunks.clear()
            # Legacy peers may omit the list. An explicit empty list is authoritative.
            if confirmed and "artifacts" in event:
                self.artifacts.clear()
            for artifact in event.get("artifacts") or []:
                self._remember_artifact(artifact)
        elif kind == "artifact-update":
            self._ingest_artifact_update(event)
        elif kind != "status-update":
            raise ValueError("unrecognized A2A task event")
        status = event.get("status")
        if isinstance(status, dict) and status_name(status):
            self._ingest_status(status, confirmed=confirmed)
        elif confirmed:
            raise ValueError("A2A lookup task snapshot has no status")

    def _ingest_status(self, status: dict[str, Any], *, confirmed: bool) -> None:
        previous = status_name(self.status) if self.status else ""
        self.status = status
        state = status_name(status)
        if state == previous:
            return  # A replayed frame, polled snapshot or resubscribe echo of the state already seen.
        # Intermediate remote state is never the final outcome in the observer.
        if state not in STOP_STATES or not confirmed:
            # A state reached again after a different one (working, auth-required, working) is a new
            # update. The first visit keeps the bare state key so restarted handlers still dedup on it.
            # Once a terminal state was seen, nothing resumes, so a repeat keeps the bare key and dedups.
            visit = 1
            if not TERMINAL_STATES & self._state_visits.keys():
                visit = self._state_visits[state] = self._state_visits.get(state, 0) + 1
            identity = state if visit == 1 else f"{state}#{visit}"
            self.post("task_status", identity, {"state": state, "evidence": "provisional"})

    def _remember_artifact(self, artifact: dict[str, Any]) -> None:
        art_id = artifact.get("artifactId")
        if not isinstance(art_id, str) or not art_id:
            raise ValueError("A2A artifact is missing identity")
        self.artifacts[art_id] = artifact
        # Keep artifact notices compact. The completed result carries the actual mapped output.
        self.post("task_artifact", art_id, {"artifact_id": art_id})

    def _ingest_artifact_update(self, event: dict[str, Any]) -> None:
        artifact = event["artifact"]
        art_id = artifact["artifactId"]
        if not event.get("append"):
            self._chunks[art_id] = list(artifact.get("parts", []))
        elif art_id in self._chunks:
            self._chunks[art_id].extend(artifact.get("parts", []))
        if art_id not in self._chunks:
            return
        last = event.get("lastChunk")
        if last is True:
            self._remember_artifact({**artifact, "parts": self._chunks.pop(art_id)})
        elif last is None:
            # lastChunk is optional: an update that does not say more is coming is the artifact as it stands.
            # Keep the buffer so a later append to the same artifact still extends it.
            self._remember_artifact({**artifact, "parts": list(self._chunks[art_id])})

    def snapshot(self) -> dict[str, Any]:
        return {"id": self.task_id, "status": {**self.status, "state": status_name(self.status)},
                "artifacts": list(self.artifacts.values())}
