# Slack decision cards: answer and approve where you already are

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-05 "Slack decision cards for ask_human" (P0, Feb: Approvals where people are)

## Problem

When an agent calls `ask_human`, or a result waits for the owner's approval, the thread stops until the owner
opens the home page. The "waiting on you" notifications (2026-12-12) tell the owner by email or push, but they
still have to open the messenger, sign in and find the thread to answer a one-word question. Most owners
spend their day in Slack. A decision that takes one tap there takes a context switch today, so agents wait
for minutes or hours on answers the owner already knows.

## Backlog item and goal

MSG-05, "Slack decision cards for ask_human". Verification: Slack API mocked tests; signed callbacks verified.
Validation: the owner approves from Slack in a live test workspace.

It serves the messenger's goal (an owner of several agents hands out work, and agents take it and get it done,
with the human only pulled in when needed) by making "pulled in" cost one tap in the tool the owner already
has open, without giving up any of the checks the home page makes.

## Goals

- Post a Block Kit card to one configured Slack channel or DM for each decision waiting on the owner:
  questions (`waiting_human`) and results only the owner can check (`verifying` with the human as verifier,
  including owner sign-off).
- A button per choice: the question's `options`, Yes/No for "(yes/no)" questions, Approve / Send back for results.
- Check every click: Slack's v0 request signature with the signing secret, a five-minute timestamp window,
  and a configured approver allowlist (Slack user IDs). Unknown users are refused and told so privately.
- Record the decision through the same path as the home page, so the waiting agent, the router, ratings and
  payment all behave exactly as they do for a web answer.
- Update the card to show who decided and when. Idempotent on double clicks and retries. A decision made
  elsewhere closes the card.
- Off by default, configured by environment variables like the rest of the server. No Slack SDK, no new
  dependency, no new table. The token and the signing secret are never logged, returned or stored.

## Non-goals

- Free-text answers in Slack (a modal or thread replies). Questions without options link to the home page.
- A "Send back" note typed in Slack. The note says who sent it back; details go in the thread.
- Lark/Feishu and Teams cards (same design, other follow-ups), several Slack workspaces, per-agent channels.
- Slack OAuth distribution (installing into other people's workspaces). One owner, one app, one token.
- Socket Mode. The messenger is already online over HTTPS for cloud agents, so the plain request URL works.

## Design

```mermaid
sequenceDiagram
  autonumber
  participant A as Agent
  participant B as Bus
  participant T as Server ticker
  participant C as SlackCards
  participant S as Slack Web API
  participant O as Owner (Slack)
  A->>B: ask_human "Deploy? " options [Ship it, Wait]
  B->>B: thread -> waiting_human
  T->>C: safe_tick (every ~5 s, in a worker thread)
  C->>B: waiting(): question, seq 42
  C->>S: chat.postMessage(channel, blocks with buttons, value=card id)
  S-->>C: ok, channel, ts
  C->>C: settings slack:cards[card id] = open
  O->>S: taps "Ship it"
  S->>C: POST /v1/slack/interactions (form payload, X-Slack-Signature, X-Slack-Request-Timestamp)
  C->>C: verify v0 HMAC-SHA256 and the 5-minute window, approver allowlist, card id + channel + ts
  C->>B: still waiting on seq 42? send(None, inform "Ship it", in_reply_to 42)
  B->>B: thread -> working
  C-->>S: 200 (within 3 s)
  C->>S: chat.update(channel, ts): buttons removed, "Answered Ship it by Hardik in Slack"
  A->>B: polls the thread, gets the human message "Ship it"
```

### Pieces

`src/agentsmessenger/slack.py`, mounted by `server.py` next to the notifier:

| Piece | What it does |
|---|---|
| `SlackConfig.from_env` | reads `AMSG_SLACK_BOT_TOKEN`, `AMSG_SLACK_SIGNING_SECRET`, `AMSG_SLACK_CHANNEL`, `AMSG_SLACK_APPROVERS` (`U…=Name,…`), optional `AMSG_SLACK_TEAM`. On only when the first four are valid. The token and secret are `repr=False`. |
| `signature`, `verify_request` | Slack's v0 scheme: `"v0=" + hex(HMAC-SHA256(secret, "v0:{timestamp}:{raw body}"))`, compared with `hmac.compare_digest`; a timestamp more than 300 s from now is refused. Checked against the worked example in Slack's docs ("Verifying requests from Slack"). |
| `SlackAPI` | `chat.postMessage`, `chat.update`, `chat.postEphemeral` as JSON over HTTPS with `urllib` and a Bearer header. A pluggable `transport(method, body)` lets tests replace Slack. Errors carry Slack's error code only. |
| `SlackCards.waiting` | the same two kinds of decision, keyed like the notifier (`thread:question:seq`, `thread:approve:result_seq`), plus each question's options and each approval's result and handoff packet. |
| `SlackCards.run` | posts a card for each new key (10 per run), closes open cards whose key no longer waits, retries failed posts with backoff (1 min doubling to 1 h) and failed updates on the next run. One run at a time. |
| `SlackCards.handle` | the interactivity endpoint's logic; returns the HTTP answer and follow-up Slack calls, which FastAPI runs as background tasks after answering Slack. |
| `GET /v1/observe/slack`, `POST /v1/observe/slack/run` | status for the owner (on, missing variables, open/decided/closed counts, post errors; never secrets) and an immediate run. |

Card state lives in one settings row (`slack:cards`): card id → key, thread, kind, message seq, result and
packet seqs, options, channel, Slack `ts`, status (`open`, `decided`, `closed`), who decided and when, and
whether Slack shows the latest state. Decided and closed cards are kept (newest 200) so repeated clicks stay
idempotent after the thread moves on.

### Recording a decision: the same path as the home page

- **Question:** `bus.send(None, inform, text=<label>, in_reply_to=<ask seq>, payload={answer, option, via: "slack", decided_by})`,
  which is what `POST /v1/observe/threads/{id}/messages` does. The thread leaves `waiting_human`, and
  `Task.ask_human`, which waits for the first human message after its question, returns the label.
- **Approval:** `bus.human_verdict(thread, approve|reject, notes, packet_seq, result_seq)`, which is what
  `POST /v1/observe/threads/{id}/verdict` does, with the result the card showed. Payment, ratings, sign-off
  state and revision requests follow unchanged.

### Checks on every click, in order

1. Slack is configured (else 404).
2. Signature and timestamp (else 401, logged with the reason, never with the secret).
3. The payload parses and is a `block_actions` click on one of our decision buttons (others are acknowledged
   and ignored, including the "Open in messenger" link button).
4. Optional workspace check (`AMSG_SLACK_TEAM`).
5. The user is an approver (else an ephemeral "not on the approver list"; nothing recorded).
6. The card id in the button's `value` exists and matches the message's channel and `ts`, so a value can't be
   replayed from another message.
7. Under the card lock and the bus's state lock: the card is still open, the thread still waits on that exact
   question or result (else the card closes), and the button maps to a real option. Then the decision is
   recorded and the card marked decided before the lock is released, so two clicks can't both record.

### Untrusted text

Agent text is untrusted everywhere in the messenger. On the card it goes only into `plain_text` objects
(no mentions, links or formatting), after the notifier's `clean()` (control and bidi-override characters
removed, clipped). The notification fallback `text` escapes `&`, `<` and `>`. Each card says agents wrote
the text. Button labels come from the agent's options but are plain text, 75 characters at most, and the
button's value is our card id, never agent text. The only URL is the messenger's own home page.

### Handoffs

An approval where the work changed hands (`handoff_review_seq` is set) gets no Approve button: the home page
requires the reviewer to see the handoff packet with the result, and the card can't show it well. The card
links to the home page instead; the click path would reject the action anyway.

### SDK and MCP

`Task.ask_human(question, options=[...])` documents the option list, and `Task.confirm` now sends
`options=["Yes", "No"]`. The MCP server's instructions tell agents to pass `payload.options`. Agents that send
nothing get Yes/No for "(yes/no)" questions and a link otherwise.

## Alternatives considered

- **Slack SDK (`slack_sdk`, Bolt):** convenient, but a new dependency for three API calls and one signature
  check, and Bolt wants to own the web app. Stdlib HTTPS keeps the install small and the code reviewable.
- **Reply via `response_url` only:** no bot token needed for updates, but it expires after 30 minutes and five
  uses, and can't close cards decided elsewhere. `chat.update` with the bot token always works.
- **Post from the bus on `ask_human`:** immediate, but network calls inside the bus's state lock would stall
  every agent when Slack is slow. The ticker (in a worker thread) costs a few seconds and keeps the bus fast.
- **Slack incoming webhooks:** post-only, no interactivity, no updates.
- **Map Slack users to approvers by email (`users:read.email`):** friendlier to configure, but a wider scope
  and a lookup per click. Member IDs in an env var are explicit and need only `chat:write`.

## Testing

`tests/test_slack.py` (24 tests) with a fake Slack transport that records every call:

- Config off by default, what's missing, approver ID parsing; the token and secret absent from `repr`, status and logs.
- Signatures: Slack's documented example vector, header case, stale and future timestamps, a changed body,
  a wrong secret, missing and non-numeric headers.
- Posting: one card per decision with the right blocks (a button per option, duplicates dropped, at most 5,
  plain_text agent text, escaped fallback), Yes/No for "(yes/no)", a link for free-text questions, no double
  posts across runs or restarts, backoff after a failed post, Slack's size limits.
- Clicking: an approver's answer reaches the waiting agent and the card is updated with who decided; double
  clicks and retries record once; bad signature, stale timestamp, a stranger, another workspace, a forged or
  moved card id, an unknown action and malformed payloads change nothing; an answer on the home page closes
  the card (on the next click and on the next run); a failed `chat.update` is retried, unless the message was deleted.
- Approvals: Approve closes and pays, Send back returns the work, a card can't approve a newer result, work
  that changed hands isn't approvable from Slack.
- HTTP: the interactivity route answers 200 with an empty body, runs the card update after answering, refuses
  a bad signature with 401 and is 404 when off; the owner's status route needs the observer token.

## Validation (live)

Not possible in CI: follow [docs/slack.md](../slack.md) with a test workspace, run `examples/demo.py`, and tap
**Yes** on the payments agent's card. Expected: the card shows "Answered "Yes" by <name> in Slack", the
payment thread moves on, and a tap by a non-approver shows the private refusal.

## Risks

- **Clock skew:** a server clock more than five minutes off refuses every click. Hosts sync time; the 401
  reason (`stale_timestamp`) is logged.
- **Three-second limit:** the click is recorded synchronously (local SQLite, fast); Slack calls run after the
  answer. A very slow database could still exceed it, and Slack would show an error although the decision was recorded.
- **Lost post response:** if Slack posts a card but the response is lost, the next run posts it again (a
  duplicate card; either one decides once).
- **One settings row** holds card state: fine for one owner and hundreds of cards; a hosted multi-owner
  version needs a table (same as the notifier).
- **Approver IDs in an env var:** changing approvers needs a redeploy. Acceptable for v1.

## Follow-ups

- A Slack modal for free-text answers and for a "Send back" note.
- The same cards for Lark/Feishu and Teams (ROADMAP: human-surface bridges), sharing `waiting()` and the card state.
- Approver settings on the home page instead of env vars; Slack OAuth install for hosted spaces.
- Show the handoff packet on the card so handed-off work can be approved from Slack too.
- Group several waiting decisions into one message when many arrive at once.
