# A2A bridge: keep artifact updates that do not set lastChunk

Status: proposed (draft PR) · Date: 2026-12-22 · Type: bug fix

## Problem

`Timeline._ingest_artifact_update` (in `a2a_stream.py`, used by `A2AProxy` for streaming remote A2A agents) only
recorded an artifact when an update carried `lastChunk: true`. In the A2A spec both `append` and `lastChunk` are
optional, and common peer SDKs send a whole artifact as a single update with neither flag set. Such an update sat in
the chunk buffer and was never recorded:

1. the peer streams `artifact-update` (no `lastChunk`), then `status-update: completed`;
2. the bridge stops on the final status and asks `GetTask` to confirm; a legacy peer's snapshot omits `artifacts`;
3. the `task` snapshot clears the chunk buffer, so `snapshot()` has no artifacts, no `task_artifact` notice is
   posted, and the thread gets an empty `result` (the remote agent's answer is lost).

## Fix

- `lastChunk: true` behaves as before: the buffered parts become the artifact and the buffer is released.
- `lastChunk: false` behaves as before: the parts stay buffered until the last chunk.
- `lastChunk` absent: the buffered parts are recorded as the artifact as it stands, and the buffer is kept so a later
  `append` to the same artifact still extends it. The `task_artifact` notice keeps its key (`artifactId`), so it is
  posted once per artifact.

## Tests

`tests/test_a2a_artifact_last_chunk.py` drives `Timeline` directly with a fake messenger (no HTTP): a single update
without `lastChunk`, appends without `lastChunk`, and an explicit `lastChunk: false` sequence. The first two fail on
main.

## Trade-offs and assumptions

- Assumes an update that does not say more is coming describes the artifact as it currently stands. A peer that
  streams appends without ever setting `lastChunk` now has its partial artifact recorded after each chunk instead of
  never; if the stream breaks, the bridge keeps what it received rather than nothing. Peers that set
  `lastChunk: false` explicitly keep the old "publish only when complete" behaviour.
- Only `None` (absent) counts as absent; any other non-`true` value keeps the old buffering behaviour.
- A confirmed snapshot that carries an `artifacts` list stays authoritative, as before.
