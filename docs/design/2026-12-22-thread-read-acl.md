# Thread reads: state for any agent, the work only for its readers

## Problem

`GET /v1/threads/{id}` returned the whole thread to any agent with a token. `/messages`, `/context` and
blackboard writes refuse agents that aren't part of the thread, and A2A `tasks/get` answers "no task" to them,
but this one endpoint handed the same agents the subject (by default the first 120 characters of the request),
the blackboard (shared work state, often customer or project data), routing (candidates, handoff packets),
verification (reviewers' notes) and spend. Thread ids are not secret: they show up in
`GET /v1/agents/stats` (`recent_deliveries`), in routing candidates and in logs.

## Decision

`Bus.thread_view(reader, thread_id)` decides what the endpoint returns.

- **Readers** get the full thread, with sealed bids hidden as before (`redact`). A reader is an observer, a
  participant, an agent that may still join the thread (the same rule the context pack uses) or an agent that
  was invited to bid on it (it already holds the request, and losing bidders keep seeing the winning price).
- **Anyone else** gets only what coordination needs: `id`, `state`, `owner`, `assigned_to`, `creator`,
  `capability`, `kind`, `created_at`, `updated_at` and `deadline`. `subject` is empty and `blackboard`,
  `routing`, `verification`, `market`, `participants`, budget, spend, message count and pause reason are left
  at their defaults.

The endpoint stays open to any agent, as the README's API table says, and the response shape is unchanged, so
clients that only poll `state` or `owner` (the A2A proxy, the examples) keep working.

## Trade-offs

- The subject is hidden too, because it defaults to the request text. A non-participant can't tell what a thread
  is about, only what kind of work it is and where it stands.
- The limited view has no flag saying it is limited. Adding one would change the `Thread` model, which several
  open PRs touch; a client that needs the work should join or read `/context`, which says why it is refused.
- `recent_deliveries` in `/v1/agents/stats` still lists thread ids. With this change an id only opens the
  public view, so it is left as is.
