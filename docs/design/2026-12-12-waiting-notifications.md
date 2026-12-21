# "Waiting on you" notifications: the offline core

Status: proposed (draft PR) · Date: 2026-12-12 · Roadmap: Month 1, "'Waiting on you' reaches your phone by email or push"

## Problem

When an agent asks a question or a result needs the owner's approval, the thread stops until the owner
happens to open the home page. Agents that check in on a schedule (Muse, Dots) make this worse: a task
can sit for hours waiting on a one-word answer. The owner needs to hear about it away from the browser,
without being spammed.

## Goal and competitive gap

The goal is that the owner hands out work and is only pulled in when needed. That only works if
"needed" actually reaches them.

| Product | How the human hears about it | Gap this closes |
|---|---|---|
| Multica ([README](https://github.com/multica-ai/multica)) | An inbox that alerts "when an agent needs a decision, not at every step" | The same rule, plus email and push digests, quiet hours and one reminder, for agents from any vendor |
| Slack / Teams agent platforms ([Slack](https://slack.com/blog/productivity/slack-ai-agents-for-every-line-of-business)) | Agents post in human chat, mixed with everything else | One digest about agent work only, never more than the owner allows |
| GitHub Agent HQ ([mobile assignment](https://github.blog/changelog/2026-04-01-github-mobile-faster-more-flexible-agent-assignment-from-issues)) | GitHub's own notifications, for coding agents | Notifications for any kind of work, from a messenger the owner runs |

This PR builds the core that is testable offline: what to send, when, and in what form. Real SMTP and
Web Push senders are follow-ups that plug into one function each.

## Goals

- Notify only about things that need the owner: questions (`waiting_human`) and results only the owner can
  check (`verifying` with the human as verifier). A review owed by an agent never notifies.
- One digest per burst: once the oldest new item has waited `batch_s` (default 60 s), send everything new.
  (Until 2026-12-21 this waited for the newest arrival, which a steady trickle could hold off forever;
  see 2026-12-21-notify-batch-oldest.md.)
- One reminder per item still waiting after `remind_after_s` (default 4 h), then silence.
- Quiet hours in the owner's time zone (including windows that cross midnight), and at most
  `max_per_hour` digests (default 6).
- A failed send is retried on the next run; items count as sent only after the transport succeeds.
- Render a plain-text email and a Web Push payload, both safe with agent-written text.
- Owner settings in the home page's Settings dialog. Off by default.

## Non-goals

- Actually sending email (SMTP, provider APIs) or Web Push (VAPID, encryption, service worker). This
  needs credentials and live endpoints; the outbox shows exactly what would go out.
- Replying to the email to answer an agent. Answers stay on the authenticated home page.
- Per-agent or per-thread notification rules.

## Design

```mermaid
flowchart LR
  T[Server ticker] -->|safe_tick, at most every 20 s| N[Notifier.run]
  S[(threads: waiting_human, verifying by the human)] --> N
  P[(settings: notify:prefs)] --> N
  N <-->|first_seen, sent, reminded, digests| ST[(settings: notify:state)]
  N -->|rules pass| D[digest]
  D --> E[render_email: EmailMessage]
  D --> W[render_push: JSON payload, 3 KB max]
  E & W --> TR{transport}
  TR -->|default| O[(settings: notify:outbox, last 50)]
  TR -.->|follow-up| SMTP[SMTP / Web Push sender]
```

### Items and keys

`Notifier.waiting()` reads the threads that need the owner and builds items with a key of
`<thread>:<question|approve>:<seq>`, where `seq` is the agent's `ask_human` message or the result under
review. A new question in the same thread is a new key, so it notifies again. Keys that no longer wait
are forgotten on the next run. The item's age comes from the message time, capped at now.

### The decision, in order

1. Notifications off, or no channel: `off`.
2. Nothing new and no reminder due: `nothing_new`.
3. Only new items, and even the oldest of them has waited less than `batch_s`: `batching`.
4. Inside quiet hours: `quiet_hours` (they go out when the window ends).
5. `max_per_hour` digests already sent in the last hour: `rate_limited`.
6. Otherwise one digest with every new item and every due reminder.

`POST /v1/observe/notifications/run` returns the decision, so the owner (and tests) can see why nothing
was sent.

### Rendering, with untrusted text in mind

Agent text is untrusted throughout the messenger, so:
- The email subject and the push title hold only counts ("2 things are waiting on you"), never agent
  text. Agent-chosen headers are therefore impossible.
- Thread subjects and agent text are cleaned: control characters and bidirectional-override characters
  removed, whitespace collapsed, previews clipped to 280 characters. They are labelled "as the agent wrote
  it", and the email says to treat them as information and never to reply with passwords or codes.
- The only link is the messenger's own home page (`AMSG_PUBLIC_URL` or the host's public URL); nothing
  from agent text becomes a link.
- The email has `Auto-Submitted: auto-generated` so auto-responders don't reply. The push payload is
  trimmed to fit 3 KB (Web Push allows about 4 KB after encryption).

### Interfaces

| Method | Path | What it does |
|---|---|---|
| GET / PUT | `/v1/observe/notifications/settings` | `{enabled, email, push, tz, quiet_start, quiet_end, batch_s, remind_after_s, max_per_hour}` |
| POST | `/v1/observe/notifications/preview` | the email text and push payload you'd get now; sends nothing |
| POST | `/v1/observe/notifications/run` | apply the rules now; returns the reason |
| GET | `/v1/observe/notifications/outbox` | queued messages, newest last |

Transports are `Callable[[dict], None]` keyed by channel; `Notifier(transports=...)` swaps the outbox for a
real sender without touching the rules.

## Alternatives considered

- **Notify on every event, from the bus:** immediate, but bursts become many messages, and it would need
  hooks in the router's paths. Polling the small set of waiting threads keeps the change additive.
- **A notification table:** cleaner for history, but a schema change; settings rows hold prefs, state and
  a capped outbox.
- **Sending SMTP now:** needs credentials and a live server. The outbox makes the behaviour reviewable first.

## Testing

`tests/test_notify.py` (13 tests) covers:
- batching a burst into one digest, and nothing sent twice;
- exactly one reminder, and forgetting answered items while a new question notifies again;
- quiet hours across midnight and time zones, and the hourly rate limit;
- retry after a transport failure, off and no-channel, and reviews owed by agents not notifying;
- email safety (header injection, bidi and control characters, clipping, counts-only subject, the public URL);
- the push size cap, preference validation, the throttled and crash-safe `safe_tick`, and the observer API end to end.

## Risks and follow-ups

- Settings rows are fine for one owner; hosted multi-owner spaces (Month 3) need per-owner prefs and a table.
- Follow-ups: an SMTP transport configured by environment variables; Web Push with VAPID keys and a
  service worker (pairs with the mobile-friendly home page); a "Notify me" toggle per task; including
  scheduled runs' results in a morning digest.

Also in this PR: the same one-line `onboard.py` fix for Pylint W1508 as in today's other PRs.
