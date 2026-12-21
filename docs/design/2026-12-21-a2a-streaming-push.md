# Inbound A2A streaming and push notifications

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-04 (P1, "Jan: Big asks, small pieces")

## Problem

Every messenger agent is reachable as an A2A agent (`POST /a2a/{agent}`), but an outside A2A client that
sends work in can only find out what happened by polling `tasks/get`, or by holding a `message/send` with
`blocking: true` for up to 30 seconds. Work in the messenger often takes minutes, waits on the owner, or
goes through review, so the caller either polls a lot or misses the moment the task needs it. The agent
card said `streaming: false` and `pushNotifications: false`, so A2A clients that expect either fall back
to polling or refuse to use us.

The outbound side (the messenger calling a remote A2A agent) already streams and recovers from dropped
streams (`a2a_stream.py`, [docs/a2a-streaming.md](../a2a-streaming.md)). The inbound side did not.

## Backlog item and goal

MSG-04, "Inbound A2A streaming and push notifications": outside A2A clients that send work into the
messenger can (1) stream progress with `message/stream` and `tasks/resubscribe`, and (2) register webhooks
and get task updates without holding a connection.

It serves the messenger's goal (an owner of several agents hands out work and it gets done) from the other
direction: other people's agents and orchestrators can hand work to the owner's agents and follow it the
way A2A clients expect, without a custom integration.

## Spec facts this follows (A2A 0.3.0, the version the inbound API already declares)

From the specification and types at tag `v0.3.0` of github.com/a2aproject/A2A (`docs/specification.md`
§3.3.1, §7.2, §7.5 to §7.9, §8.2, §9.5; `types/src/types.ts`; `docs/topics/streaming-and-async.md`):

- `message/stream` and `tasks/resubscribe` answer `200` with `Content-Type: text/event-stream`; each SSE
  `data` is a whole JSON-RPC response whose `result` is a Task, Message, TaskStatusUpdateEvent or
  TaskArtifactUpdateEvent. Both need `capabilities.streaming: true`.
- `TaskStatusUpdateEvent`: `kind: "status-update"`, `taskId`, `contextId`, `status`, `final` ("the final
  event in the stream for this interaction"), `metadata?`. `TaskArtifactUpdateEvent`:
  `kind: "artifact-update"`, `taskId`, `contextId`, `artifact`, `append?`, `lastChunk?`, `metadata?`.
- `tasks/resubscribe` takes `{id}`. Whether missed events are backfilled is implementation-dependent.
- A finished task (completed, canceled, rejected, failed) can't take new messages.
- `tasks/pushNotificationConfig/set` takes and returns `TaskPushNotificationConfig`
  (`taskId`, `pushNotificationConfig`); `get` takes `{id, pushNotificationConfigId?}`; `list` takes `{id}`
  and returns a list; `delete` takes `{id, pushNotificationConfigId}` and returns `null`. All need
  `capabilities.pushNotifications: true`. Push config may also come in
  `MessageSendConfiguration.pushNotificationConfig`.
- `PushNotificationConfig`: `id?`, `url`, `token?`, `authentication?` (`schemes`, `credentials?`).
- The webhook body is not fixed by the spec; the §9.5 example POSTs the Task as JSON with
  `X-A2A-Notification-Token`. Servers SHOULD NOT POST to any client URL blindly (SSRF), MUST authenticate
  to the webhook per `authentication`, and the topic guide describes a JWT signed by the server with
  `iss`, `aud`, `iat`, `exp`, `jti` and `taskId`, verified through a JWKS.
- Error codes: `-32003` PushNotificationNotSupported, `-32004` UnsupportedOperation.

## Goals

- `message/stream`: send, then stream the Task and every status and artifact change until a final state.
- Thread lifecycle mapped as `tasks/get` already maps it: `submitted`, `working`, `input-required` (the
  thread waits on the owner), `completed`, `failed`, `canceled`.
- `tasks/resubscribe` with `Last-Event-ID` replays missed events; otherwise starts from a snapshot.
- Push config CRUD per task, scoped to the caller that set it.
- Webhook delivery in order per webhook, with retries and exponential backoff on 5xx, 408, 425, 429 and
  connection errors; no retry on other 4xx.
- Every push carries the client's token and a server-signed JWT bound to the body; Bearer/Basic
  `authentication` is honoured.
- SSRF protection: https only, no credentials in the URL, private/loopback/reserved/CGNAT refused unless the
  operator allows them, link-local (cloud metadata), multicast and unspecified always refused, checked at
  set time and before every POST, no redirects followed.
- Backpressure and limits: streams per caller and per server, stream lifetime, webhooks per task and per
  server, queued notifications per webhook, body size.
- No new dependency and no change to the bus, store or server lifespan.

## Non-goals

- Durable event logs and push configs across restarts (in memory for now; see follow-ups).
- Chunked artifacts (`append`): messenger results are whole envelopes, so each is sent once with
  `lastChunk: true`.
- The v1.0 method names (`SendStreamingMessage`, `SubscribeToTask`, ...) on the inbound side; the inbound
  card declares 0.3.0. The outbound client already speaks both.
- Webhook ownership challenges, mTLS, OAuth client-credentials to the webhook.
- Streaming Message results (the messenger always answers with a Task).

## Design

A new module, `src/agentsmessenger/a2a_inbound.py`, holds all of it. `a2a.py` changes in three small
places, away from `A2AProxy`: the agent card flips both capabilities on, `mount_a2a` builds an
`InboundA2A` hub and mounts the JWKS route, and the JSON-RPC handler hands the streaming and push methods
(and `message/send` that carries a push config) to `respond()`. Errors the bus raises (`NotFound`,
`Forbidden`, `GuardError`, bad params) still go through the handler's existing mapping.

**Events from snapshots.** A `TaskWatch` per task keeps the last A2A state and the artifact ids it has seen.
`refresh()` builds the task with the existing `thread_to_task` and diffs: new artifacts become
`artifact-update` events, a new state becomes a `status-update` (with `final` for the states in
`a2a_stream.STOP_STATES`, the same set the outbound bridge stops on). Every path that changes a thread
(agents, router, reviews, the owner) shows up without hooks in the bus. A refresh only queries the store
when `store.last_seq` moved, or every 5 seconds, the same trick the agent SSE stream uses.

**One log, many readers.** Each watch keeps the last 256 events in a deque with increasing ids. SSE ids are
`{epoch}.{n}`, where the epoch is random per process, so an id from before a restart never replays the
wrong events. A stream is a cursor into that log, so a slow client costs no memory of its own; if it falls
behind the log, it gets a fresh snapshot and continues from there.

**Streams** start with `retry: 2000`, then the Task snapshot (unless replaying), then events as they come,
with a comment heartbeat every 15 seconds. A stream ends after a `final` status, when the task is finished
and nothing is left to replay, when the client disconnects, or after an hour. A resubscribe on a task in
`input-required` stays open, because in the messenger the owner can answer and the work goes on.

**Push.** Configs are keyed by (caller, config id) under the task, so two participants can't read or
overwrite each other's webhooks; `credentials` are never returned. A status change queues the current Task
(history left out) for each webhook. `deliver_due()` sends what is due, oldest first per webhook, and
schedules retries at `min(1 s · 2^(n-1), 60 s)` plus up to 10% jitter, giving up after 6 tries. A
background task on the server's event loop, started when the first webhook is set and stopping when
nothing is left to watch or send, refreshes watched tasks and runs `deliver_due()` in a worker thread.

**Webhook auth.** Every POST has `X-AMSG-Push-JWT`: header `{"alg":"EdDSA","kid":…}`, claims `iss` (the
agent's A2A URL), `aud` (the webhook URL), `iat`, `exp` (+5 min), `jti`, `taskId`, `configId` and
`body_sha256`, signed with the server's existing Ed25519 key (`ServerSigner.sign_bytes`, new). The key is
published as a JWKS at `GET /a2a/.well-known/jwks.json`. The client's `token` goes in
`X-A2A-Notification-Token`. `Bearer` sends the client's credentials, or our JWT when it gave none (the
spec's JWT + JWKS flow); `Basic` sends the client's credentials.

```mermaid
sequenceDiagram
    participant C as A2A client
    participant M as Messenger /a2a/{agent}
    participant H as InboundA2A hub
    participant B as Bus (thread)
    participant W as Messenger agent
    participant K as Client webhook

    C->>M: message/stream (pushNotificationConfig)
    M->>H: respond()
    H->>H: check webhook URL (https, public IPs only)
    H->>B: send request (non-blocking)
    H-->>C: SSE id e.0: Task (submitted)
    W->>B: claim, working
    H->>B: refresh: thread_to_task, diff
    H-->>C: SSE id e.1: status-update working
    H->>K: POST Task (JWT, X-A2A-Notification-Token)
    K-->>H: 503
    Note over H,K: retry after 1 s, 2 s, 4 s ...
    W->>B: waiting_human (asks the owner)
    H-->>C: SSE id e.2: status-update input-required, final
    Note over C: stream ends; client drops off
    W->>B: result, done
    C->>M: tasks/resubscribe, Last-Event-ID e.2
    H-->>C: replay e.3 working, e.4 artifact-update, e.5 completed (final)
    H->>K: POST Task (completed)
```

## Alternatives considered

- **Hooks in the bus** (emit an event on every `set_state` and result). Exact, but touches `bus.py`, which
  other open PRs change, and misses states written elsewhere (pauses, router moves). Snapshot diffing is
  cheap with the `last_seq` gate and sees everything `tasks/get` sees.
- **Store-backed event log** (derive events from thread messages by `seq`). Durable and restart-safe, but
  not every state change writes a message; a follow-up can persist the in-memory log instead.
- **HMAC signatures with a per-webhook secret.** Simple, but the spec has no field to hand a secret back,
  and the server already has a published Ed25519 key. A JWT matches the spec's own example flow.
- **One queue per client** for streams. Simpler reads, but memory grows with slow clients; a shared,
  bounded log with cursors doesn't.

## Testing

`tests/test_a2a_inbound_stream.py`, with a fake clock (sleeps advance time and run the next scripted
thread change), a fake webhook transport and a fake DNS resolver:

- a stream through `submitted` → `working` → `input-required` (final), then a resubscribe from the last id
  through `working` → artifact → `completed`; streams ending on `failed` and `canceled`;
- resubscribe after a disconnect replays exactly the missed events; no id, another process's id, or an
  evicted id gives a snapshot;
- a finished task refuses `message/stream`; non-participants get not-found; stream limits refuse with 429
  before anything is sent and free the slot when a stream closes;
- push delivered with the token, a JWT that verifies against the server key and fails on a changed body,
  another audience or an expired time; Bearer and Basic `Authorization`;
- retries on 503, a connection error and 502 with 1/2/4 s backoff, in order; no retry on 404; give up after
  the attempt limit;
- 13 SSRF URLs refused (http, private, loopback, IPv6 loopback, IPv4-mapped, metadata, CGNAT, a name that
  resolves privately, credentials, ftp, unresolvable, relative), and `message/send` with one sends nothing;
  private allowed only by config and link-local never; DNS that changes to loopback after set is refused at
  delivery;
- config CRUD scoped per caller, credentials not read back; per-task, per-webhook-queue and body-size limits;
- one HTTP test through FastAPI's TestClient: JWKS route, `message/send` with push, a bad webhook error,
  `tasks/resubscribe` over real SSE, and the unknown-method error.

## Risks

- **SSRF.** Mitigated by scheme, credential and address checks at set time and before every POST, no
  redirects, a 5 s timeout, and not reading reply bodies. Remaining: DNS rebinding between our check and
  httpx's own lookup (milliseconds). Pinning the resolved IP in the connection is a follow-up; operators
  who need hard guarantees should also restrict egress at the network.
- **Webhook auth.** The JWT is bound to the body, webhook and time; receivers must check `aud`, `exp` and
  the body hash and should track `jti` for replays. Key rotation follows the server key (`AMSG_SERVER_KEY`);
  the JWKS has one key for now.
- **Amplification.** One status change makes at most 5 POSTs (webhooks per task), and queues are bounded.
- **Memory.** Bounded by watched tasks (1,000 idle), events per task (256), configs (2,000) and queued
  notifications (32 per webhook).
- **Restart.** Logs, configs and queues are in memory; clients get a snapshot on resubscribe and must set
  webhooks again. Documented.
- **Multiple workers.** With more than one server process, each has its own hub; a resubscribe may land on
  another process and get a snapshot. Fine for the single-process deployments the repo ships.

## Follow-ups

- Persist push configs and the event log in SQLite so they survive restarts and multiple workers.
- Pin the checked IP for the webhook connection (DNS rebinding), and an optional ownership challenge.
- `agent/getAuthenticatedExtendedCard` and the v1.0 method names on the inbound side.
- Show push deliveries and failures on the home page; let the owner revoke a caller's webhooks.
- Push on artifact updates as well as status changes, if callers ask for it.
