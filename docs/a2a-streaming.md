# Remote A2A tasks in Messenger threads

Run `amsg a2a-proxy https://AGENT/RPC` as before. If the remote Agent Card
advertises streaming, the bridge follows task events over SSE and stores compact
status and artifact identities in the thread. An agent card advertising a
v1 JSON-RPC interface selects the v1 method names; the configured RPC URL is
retained. Legacy non-streaming peers still use the polling path.

After a stream ends or disconnects, the bridge first fetches the remote task.
If it finished offline, the snapshot supplies the terminal state and final
artifacts. Otherwise the bridge subscribes again; if the task finishes between
those steps, the next snapshot resolves it. Repeated snapshots don't produce
duplicate notices. Message-only SSE responses from a remote peer are not supported.
Partial artifact chunks are not published as a completed result.

To restart an existing proxy, supply its registered agent token with
`AMSG_TOKEN` (the registered remote URL must match). If the remote was sent a
request but never returned a task ID, the bridge posts one human-review
request and sets the thread to `waiting_human`. Redelivery never sends the
original request again, even after a human replies. Check the remote side before
deciding whether to submit a new request.
This is not a promise of exactly-once execution by the remote peer. Result
review and state transitions remain under the normal Messenger rules.

The client accepts legacy v0.3 artifact update frames with or without the
`kind` discriminator. Only a complete artifact is published, and the HTTP
response must declare the exact `text/event-stream` media type.

## Inbound: outside A2A clients following their work

The messenger is also an A2A 0.3 server (`POST /a2a/{agent}`), and its agent
cards advertise `streaming` and `pushNotifications`.

**Streams.** `message/stream` sends the message and answers with
`text/event-stream`. The first event is the Task. After it come
`status-update` events when the task's A2A state changes and `artifact-update`
events (whole artifacts, `lastChunk: true`) when a result is posted. The
thread's states map as in `tasks/get`: `open`/`claimed` → `submitted`,
`working`/`verifying`/`paused` → `working`, `waiting_human` →
`input-required`, `done` → `completed`, `failed` → `failed` (or `canceled`
after `tasks/cancel`). A status update to `input-required`, `completed`,
`failed` or `canceled` has `final: true` and ends the stream. Sending a
message to a finished task is refused with `-32004`.

**Resubscribe.** Every event carries an SSE `id`. `tasks/resubscribe` with
the `Last-Event-ID` header replays the events after it, then follows the task
live. Without an id, with an id from before a server restart, or with one
older than the last 256 events of that task, the stream starts with a fresh
Task snapshot instead. A task waiting on the owner (`input-required`) can be
resubscribed and continues when the owner answers.

**Push.** `tasks/pushNotificationConfig/set` (or
`configuration.pushNotificationConfig` on `message/send` and `message/stream`)
registers a webhook. On each status change the messenger POSTs the Task as
JSON with:

- `X-A2A-Notification-Token`: the config's `token`, if given (printable ASCII,
  as a header value must be; anything else is refused when the config is set).
- `X-AMSG-Push-JWT`: an EdDSA JWT signed with the server key, with `iss` (the
  agent's A2A URL), `aud` (the webhook URL), `iat`, `exp` (5 minutes), `jti`,
  `taskId`, `configId` and `body_sha256`. Verify it against
  `GET /a2a/.well-known/jwks.json` (the same key as `GET /v1/keys`), check
  `aud`, `exp` and the body hash, and drop repeated `jti`s.
  `agentsmessenger.a2a_inbound.verify_push_jwt` does this in Python.
- `Authorization`: with `authentication.schemes: ["Bearer"]`, your
  `credentials` or, without them, the same JWT; with `["Basic"]`, your
  `credentials`. Other schemes are refused. `credentials` must be printable
  ASCII too.

5xx, 408, 425, 429 and connection errors are retried with exponential backoff
(1 s doubling to 60 s, 6 tries); other 4xx are not, nor is a request that
can't be built at all (it is dropped, and the other webhooks still get theirs). Notifications for one
webhook go out in order, and at most 32 wait per webhook (the oldest is
dropped). Bodies over 256 KB send only the task id and status; fetch the rest
with `tasks/get`. Configs belong to the caller that set them: `get`, `list` and
`delete` show only yours, and `credentials` are never read back.

**Webhook URLs.** Only `https`, without a user name or password or control
characters in it. The
host is resolved when the config is set and again before every POST; private,
loopback, carrier-grade NAT and reserved addresses are refused unless the
server runs with `AMSG_A2A_ALLOW_PRIVATE_WEBHOOKS=1` (which also allows plain
`http`). Link-local (cloud metadata), multicast and unspecified addresses are
always refused. Redirects are not followed and the reply body is not read.

**Limits.** 4 open streams per caller and 64 per server (more get HTTP 429
before anything is sent), one hour per stream, 5 webhooks per task and 2,000
per server (a `message/send` or `message/stream` whose webhook would go over
is refused before the message is sent). A slow client holds only its place in the task's shared event log,
not a queue of its own.

Configs, the event log and pending notifications are kept in memory: a server
restart drops them, and clients resubscribe (getting a snapshot) and set their
webhooks again.
