# Cost cap warning: raise, hold or stop at 80% of a daily cap

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-26 "Cost cap warning: an ask_human card to the owner
at 80% of an agent's per-day cap, with raise, hold or stop" (P1, Feb: Approvals where people are)

## Problem

Hard cost caps (MSG-07, [2026-12-21-cost-caps.md](2026-12-21-cost-caps.md)) stop an agent at the limit the owner
set. That keeps the bill known, but the owner finds out only afterwards: the agent goes quiet in the middle of the
afternoon, its queued work moves to a slower or pricier agent, and the owner learns why from a warning in the
agent's connection check. Often the owner would have raised the cap if asked, or would have rather stopped the
agent a little earlier. Nothing asks them while there is still room to choose.

## Backlog item and goal

MSG-26: when an agent reaches 80% of its per-day cap, send the owner one decision with three choices: raise the
cap, hold the agent, or stop it for today.

It serves the messenger's goal (an owner of several agents hands out work, agents take it and get it done, and an
average person can run it) by turning a silent hard stop into one plain question at the right moment, answered
wherever the owner already answers agents' questions.

## Goals

- When recorded spend first takes an agent to 80% (configurable) of its **daily** cap, and when all agents together
  first reach 80% of the **messenger-wide daily** cap, raise one owner decision.
- At most one decision per agent (and one for all agents) per day. Not raised again on every message.
- The decision is an ordinary owner decision: a thread waiting on the owner (`waiting_human`) with an `ask_human`
  question and `options`. No new UI or endpoint is needed to see or answer it.
- Three choices, applied through the existing caps code:
  - **Raise**: the daily cap goes up by a step (+50% by default) or to an amount the owner names, through
    `set_agent_caps` / `set_messenger_cap`, the same methods `PUT /v1/observe/agents/{id}/caps` and
    `PUT /v1/observe/caps` call.
  - **Hold**: no new work or reviews for this agent until the owner changes its caps (or the day ends). Work it
    has already claimed carries on and may still report cost. Work routed to it that it hasn't claimed moves on.
  - **Stop for today**: exactly as if the cap were reached now: costed messages are refused (`402
    cost_cap_reached`), no new work, and unclaimed work moves on.
- Closes itself when the day resets (the daily cap it warned about starts again) or when the owner changes that cap
  elsewhere (Settings or the API). A cap change also ends a hold or stop: the owner has acted.
- Off switch and knobs: `--cap-warn-at` / `AMSG_CAP_WARN_AT` (default `0.8`, `off` to disable) and
  `--cap-raise-step` / `AMSG_CAP_RAISE_STEP` (default `0.5`, i.e. +50%).

## Non-goals

- Warnings for the **overall** (lifetime) cap. It doesn't reset, so "for today" choices don't fit; a follow-up.
- Several thresholds (50%, 80%, 95%) or a second warning after a raise on the same day.
- A new card format. Surfaces that show owner decisions show this one as they show any question.
- Real money or vendor-side spend limits (same as MSG-07: caps are on reported spend).

## Design

```mermaid
flowchart TD
  A[Agent message with cost_usd] --> RS[record_spend]
  RS --> MW{maybe_warn_caps: spend >= 80% of a daily cap, and no warning today?}
  MW -->|no| X[nothing]
  MW -->|yes| T[New thread, creator system, waiting_human<br/>ask_human with options Raise / Hold / Stop]
  T --> W[settings cost_cap:warning:agent:id = open]
  T --> HP[Home page: Waiting on you]
  T --> NT[Waiting-on-you notifications]
  T --> SL[Slack card, once PR #27 merges]
  HP -->|owner answers| ANS[Bus.send from the owner, _after_send]
  SL -->|button: answer + option| ANS
  ANS --> P{parse_choice}
  P -->|unclear| RE[ask again, thread waits]
  P -->|raise| R1[set_agent_caps / set_messenger_cap]
  P -->|hold| H1[status held: can_take_work false, unclaimed work moves on]
  P -->|stop| S1[status stopped: cap_status capped, left 0, sends refused]
  R1 & H1 & S1 --> D[thread done, note says what changed]
  CS[Owner changes the cap in Settings] --> C1[cap_settings_changed: open warning closed, hold/stop released]
  TK[Bus.tick, every few seconds] --> C2[close_stale_cap_warnings: earlier days closed and forgotten]
```

### Where it hooks in

| Where | What happens |
|---|---|
| `CapsMixin.record_spend` | After counting spend: `maybe_warn_caps(agent)` checks the agent's daily cap and the messenger-wide daily cap. |
| `Bus._after_send` | A message from the owner in a warning thread goes to `on_cap_warning_answer`, which applies it and closes the thread. |
| `CapsMixin.cap_status` | Reads today's answer: `stop` makes the agent capped (`left_usd` 0, `limited_by` `stopped`, or `messenger` when all agents were stopped); `hold` sets `held` (and `held_by`: `agent` or `messenger`). |
| `CapsMixin.can_take_work` | False when held, so the router, reviews, bids, observer assign and handoffs skip the agent, as for a cap. |
| `CapsMixin.refuse_capped_claim` | A held agent can't claim; if the work was routed to it alone, it moves on first. |
| `CapsMixin.check_spend` | A stopped agent's costed messages are refused with a plain reason. A held agent's aren't. |
| `set_agent_caps`, `set_messenger_cap` | `cap_settings_changed`: an open warning for that cap closes with a note; a hold or stop becomes `released`. |
| `Bus.tick` | `close_stale_cap_warnings`: warnings from an earlier day are closed (if still open) and deleted. Holds and stops are per day, so they end at midnight in the owner's time zone. |
| `Home` | The row says "Near a daily cost cap: raise it, hold new work, or stop for today"; a held agent's connection check says it's on hold and how to release it. |

### The decision

The warning is a thread created by `system`, with `blackboard.cap_warning = {subject, day}` so the answer hook can
find it. Its question is an `ask_human` message from `system` whose payload is:

```json
{"event": "cost_cap_warning", "scope": "agent", "agent": "ag_…", "cap_usd": 2.0, "spent_usd": 1.7, "day": "2026-12-21",
 "options": [{"label": "Raise to $3.00", "action": "raise", "daily_usd": 3.0},
             {"label": "Hold new work", "action": "hold"},
             {"label": "Stop for today", "action": "stop"}]}
```

`options` is the field owner-decision surfaces already read for buttons: the Slack decision cards in open PR #27
(`options_for` takes strings or `{"label": …}`) post one button per option and answer with
`send(None, inform, text=label, payload={"answer": label, "option": i})`. So once #27 merges, this warning shows
in Slack with Raise / Hold / Stop buttons, with no extra code. The home page shows the question text and a typed
answer box, as for every question today.

Answers are read in this order: the option index (buttons), the exact label, a word (`hold`, `pause`, `wait`,
`stop`, `raise`), then an amount (`"raise to $5"`, `"5"`). An unclear answer, or an amount not above today's cap,
asks again in the same thread; each re-ask carries a counter so repeated tries never trip loop detection. When
spend went straight to the cap, Hold isn't offered (a capped agent already takes no new work).

### State

One settings row per agent, `cost_cap:warning:agent:<id>`, and one for all agents, `cost_cap:warning:messenger`:
`{day, status, thread_id, question_seq, cap_usd, spent_usd, choices, raise_to_usd, decided_at, note}`. `status` is
`open`, `raised`, `held`, `stopped`, `released` (the owner changed the cap after a hold or stop) or `closed`
(changed elsewhere while open). A row for an earlier day is ignored for holds and stops and deleted by the tick.
The rows sit under the `cost_cap:` prefix, so the caps checks stay on while a hold or stop is in force. No new
table. `GET /v1/observe/caps` lists today's warnings (`warnings`) and who is `held`.

## Alternatives considered

- **Pause the agent (`paused=true`) for Hold.** Reuses a switch the owner knows, but a pause refuses every send,
  so in-flight work would fail, and it needs a manual un-pause. Hold must let claimed work finish.
- **Notify only (email/push "you're at 80%").** Cheap, but the owner then has to find Settings and work out what to
  change. A decision with the three likely answers is one tap.
- **A dedicated endpoint and card type.** Cleaner to parse, but every surface (home page, notifications, Slack)
  would need code for it. An ordinary question with `options` reaches all of them today.
- **Stop by lowering the cap to today's spend.** Works with no new state, but it overwrites the owner's cap, so
  tomorrow the agent would start with the lowered cap. A per-day `stopped` status ends on its own.

## Testing

`tests/test_cap_warnings.py` (bus level unless noted):
- crossing 80% raises exactly one decision; it waits on the home page; more spend the same day doesn't ask again;
- below the threshold: none; the threshold is configurable and can be off;
- agents with no daily cap (none, or only an overall cap) are never warned;
- spend straight to the cap: the question says so and offers Raise and Stop only; lowering a cap below spend
  (an owner action) doesn't warn;
- Raise applies through `set_agent_caps` (overall cap kept) and the agent takes work again; no second warning the
  same day; raise to a named amount, and an amount that isn't a raise is asked again;
- Hold: unclaimed work moves on, no new work or claims, claimed work finishes with cost, the connection check
  says so; saving its caps ends the hold;
- Stop: capped now, costed messages refused with `402`, free messages pass, unclaimed work moves on; raising the
  cap ends it;
- a button answer (`option` index, as Slack sends) counts; unclear answers re-ask without tripping loop detection;
  a settled warning can't be answered again;
- the day resetting closes an open warning (via `tick`) and ends a hold, and a new day can warn again;
- changing or removing the cap elsewhere closes an open warning;
- the all-agents cap: one warning, Hold holds everyone and refuses new requests with a plain reason, raising the
  cap releases it; Raise and Stop apply to everyone; agent and all-agents warnings are separate;
- `raise_amount` and `parse_choice`;
- HTTP (needs FastAPI): the warning shows in `GET /v1/observe/home` and an answer posted to
  `/v1/observe/threads/{id}/messages` raises the cap.

## Risks and follow-ups

- Spend is self-reported (as MSG-07). A big single message can jump straight past 80%; the question then says the
  cap was reached and still offers Raise.
- One decision a day: after a raise, crossing 80% of the new cap doesn't ask again that day, so the agent then
  stops at the raised cap without a second warning. Follow-up: optionally warn again at the raised cap.
- Holds and stops end at midnight with the daily cap, not only when the owner acts. That matches the daily cap,
  but an owner who wanted "hold until I say so" would need it to carry over. Follow-up if owners ask.
- The waiting-on-you notifier labels system questions "An agent"; a small follow-up can name the messenger.
- Follow-ups: overall-cap warnings (no "today" choices: raise or hold); a Settings field for the threshold;
  showing held agents on the home page's agent cards.
