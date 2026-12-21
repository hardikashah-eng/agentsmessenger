# OpenTelemetry spans per envelope

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-19 "OpenTelemetry spans per envelope"

## Problem

An owner running several agents can see one task at a time in the messenger's own viewer, and cost per
task on the home page. They can't open the same work in the tracing tools they already use for their
agents (agent-tracer, Langfuse, Jaeger, Grafana Tempo), so a slow or failing task can't be lined up with
the agent's own model and tool spans, and there is no cross-tool view of which agent took how long to
answer and what it cost.

## Backlog item and goal

MSG-19, "OpenTelemetry spans per envelope" (May: Policy and scale, P1, no dependencies).
Verification in the backlog: span fixtures validate against the GenAI conventions.
Validation: threads open in agent-tracer and Langfuse.

It serves the messenger's goal (easy for an owner of several agents to hand out work and have it done)
by making every task traceable where the owner already looks, with no change to the agents.

## Goals

- One trace per thread, one span per envelope, the thread itself as the root span.
- Agent turns follow the GenAI agent-span conventions: `invoke_agent {gen_ai.agent.name}`,
  `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.agent.id`, `gen_ai.provider.name`,
  `gen_ai.conversation.id` (the thread id), and `error.type` when the agent reports an error.
- A reply spans from the envelope it answers to the reply, under that envelope's span, so the tree shows
  how long each agent took.
- No new dependency: spans are built as OTLP/JSON and posted with `urllib`; no OpenTelemetry SDK.
- Off unless the operator sets the standard `OTEL_EXPORTER_OTLP_*` variables.
- Content (subjects, text, payloads) stays out unless the operator opts in with the standard
  `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`.
- Stable IDs: the same thread always gives the same trace and span IDs, so a re-export or a backfill
  doesn't create a second copy in backends that key on span IDs.
- Export can never stop or slow the server: failures back off and are retried; the post runs off the event loop.

## Non-goals

- gRPC or protobuf OTLP. Only `http/json`; other protocols are refused with a plain reason.
- Propagating W3C `traceparent` into agents, so agents' own spans join the thread's trace (follow-up).
- Splitting `tokens_used` into input and output tokens (the envelope has one number; see trade-offs).
- Metrics and logs. Traces only.
- Linking a split request's sub-task traces to the parent request (follow-up once MSG-01's plan tree lands).

## Design

New module `src/agentsmessenger/otel.py`, mounted with one line in `server.py`, plus two lines in the
server's ticker that call it only when export is on.

```mermaid
flowchart TD
  ENV[OTEL_EXPORTER_OTLP_* env] --> CFG[OtelConfig.from_env]
  CFG -->|endpoint set, http/json| EXP[OtelExporter]
  T[Server ticker, every tick] -->|enabled only, asyncio.to_thread| TICK[OtelExporter.tick]
  TICK --> CUR[(settings: otel.cursor)]
  TICK -->|messages_since cursor| SB[SpanBuilder]
  SB -->|envelope spans + root span of threads that just closed| REQ[OTLP/JSON request]
  REQ -->|urllib POST /v1/traces| BE[Collector, Langfuse, agent-tracer]
  BE -->|2xx| ADV[advance cursor]
  BE -->|error| BO[keep cursor, back off 5 s doubling to 5 min]
  O[Owner] -->|GET /v1/observe/threads/id/otlp| SB
  O -->|POST /v1/observe/otel/export| EXP
  O -->|GET /v1/observe/otel| EXP
```

**Spans.** `trace_id = sha256("amsg-trace:" + thread_id)[:32]`; `span_id = sha256("amsg-span:" + thread_id + ":" + seq)[:16]`,
with `root` in place of seq for the thread's span.

| Span | Name | Parent | Time | Key attributes |
| --- | --- | --- | --- | --- |
| Thread | `amsg.thread {kind or capability}` | none | opened to closed (or now while open) | `gen_ai.conversation.id`, `session.id`, `amsg.thread.*` (state, owner, spend, budget, verification) |
| Agent envelope | `invoke_agent {agent}` | the envelope it replies to, else the thread | from the envelope it answers to its own time, else a point | `gen_ai.*` agent attributes, `amsg.envelope.*` (intent, cost, tokens, signed, verified) |
| Human or system envelope | `human {intent}`, `system {event}` | as above | as above | `amsg.envelope.*` only (not GenAI operations) |

Status: an `error` envelope is ERROR with `error.type` (the payload's `code`, else `_OTHER`); a `done`
thread is OK, a `failed` thread ERROR.

**Live export.** The cursor starts at the newest envelope the first time export is on, so turning it on
doesn't flood the backend with history. Each tick sends up to 200 new envelopes in one request. A
thread's root span is sent when the batch holds the last envelope of a thread that has closed. The cursor
only moves after a 2xx answer.

**API (observer only).**

- `GET /v1/observe/otel`: on or off and why, the endpoint without credentials or query, header names
  (never values), cursor, spans sent, last error.
- `GET /v1/observe/threads/{id}/otlp?content=false`: the whole thread as OTLP/JSON, to post to any
  collector or open in agent-tracer, even when export is off.
- `POST /v1/observe/otel/export {"thread_id": ...}`: send one whole thread now (a backfill). 409 when
  export is off, 502 when the endpoint fails.

`check_genai(doc)` checks a request against OTLP (hex IDs, nanosecond times, end after start, kinds,
unique attribute keys, `service.name`) and the GenAI agent-span rules (known operation, span name,
`gen_ai.provider.name`, `error.type` on failure). The tests run it on every span the module makes.

## Alternatives

- **OpenTelemetry SDK as a dependency.** Standard and supports gRPC, but adds several packages and a
  global tracer provider to a deliberately small server. Rejected for now; the module's output is plain
  OTLP, so an SDK-based exporter can replace the post later without changing the spans.
- **Optional SDK, skipped when not installed.** Two code paths to test, and CI would only cover one.
- **Hook into `bus.send` to emit each span synchronously.** Lowest latency, but puts a network call on
  the write path and touches `bus.py`, which open PRs also change. The cursor in the ticker gives the
  same spans a tick later, survives restarts, and retries.
- **Random span IDs.** Re-exports and backfills would duplicate traces.

## Testing

`tests/test_otel.py`:

- IDs are stable 32/16-hex values; nanosecond times are exact.
- A finished thread is one trace; it passes `check_genai`; the reply is under the request it answers and
  spans from it; system notes hang off the root; no content without opt-in.
- Content appears only with `content=True`.
- An `error` envelope is an ERROR span with `error.type`; a failed thread's root is ERROR.
- `check_genai` reports each kind of broken span.
- Live export starts at now, sends only new envelopes, sends the root once when the thread closes, and
  sends nothing when idle.
- A failed post keeps the cursor and backs off; the next good post resets it.
- The cursor survives a restart (a new exporter on the same store resends nothing).
- Config from the standard variables: endpoint forms, URL-encoded headers, credentials hidden in status,
  grpc, `OTEL_SDK_DISABLED` and non-http URLs refused.
- API: OTLP download, 401 without the observer token, 404, status, 409 when off, backfill, 502 on failure.

Not run in the authoring environment: the API test needs FastAPI's `TestClient`; the rest ran there.
Not yet done: posting to a live Langfuse project and opening a trace in agent-tracer (the backlog's validation).

## Risks

- **Content leaving the box.** Off by default; when on, each text or payload is cut at 4,096 characters.
  Agent-written text is untrusted and goes to whatever backend the operator chose.
- **Credentials in config.** Header values and URL credentials are never shown by the status endpoint or logs.
- **Backend rejects JSON.** Some collectors only take protobuf; the status endpoint shows the HTTP error.
  OTLP partial-success responses (some spans rejected) aren't read yet.
- **Root span sent twice** if a closed thread gets another envelope later. IDs are the same, so backends
  that upsert by span ID keep one copy; others may show two.
- **Large backlogs** after a long outage go 200 envelopes per tick, about 100 per second at the default tick.

## Trade-offs and assumptions

- `http/json` only, to avoid a dependency. Assumption: the target backends (Langfuse, agent-tracer,
  the OpenTelemetry Collector) accept OTLP/JSON on `/v1/traces`.
- `tokens_used` is exported as `amsg.envelope.tokens_used`, not `gen_ai.usage.input_tokens` or
  `output_tokens`, because the envelope doesn't say which it is. Backends that chart GenAI token usage won't
  pick it up until the envelope splits the count.
- `gen_ai.provider.name` comes from the agent card's `vendor`, lower-cased, or `unknown` when blank; it is
  also sent as the older `gen_ai.system` for backends that still read it.
- `session.id` on the root is assumed to group traces into sessions in Langfuse; not checked against a
  live project.
- Spans are INTERNAL: the messenger records what agents sent rather than calling them.
- The first start skips history (safer for the backend and for privacy); history is one call per thread
  away with the backfill endpoint.
- The thread's subject is treated as content and left out by default; the root span is named by type of
  work instead.

## Follow-ups

- Hand agents a W3C `traceparent` on routed work so their own model and tool spans join the thread's trace.
- Split envelope tokens into input and output, and map them to `gen_ai.usage.*`.
- Read OTLP partial-success answers and show rejected-span counts in the status.
- Link sub-task traces to the parent request with span links once the plan tree (MSG-25) lands.
- A "Send to tracing" button on the thread view next to the OTLP download.
- Validate against a live Langfuse project and agent-tracer's OTLP ingest (TRC-05) and record the result.
