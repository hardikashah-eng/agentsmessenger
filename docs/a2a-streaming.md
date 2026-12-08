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
duplicate notices. Message-only SSE responses and inbound SSE are not supported.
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
