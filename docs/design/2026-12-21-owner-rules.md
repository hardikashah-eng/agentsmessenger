# Owner rules: plain-English rules checked on every envelope

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-23 (P1, proposed), "Feb: Approvals where people are"

## Problem

An owner with several agents hands out work and stops reading every message. Most messages are fine, but a few
kinds must never go out, whichever agent writes them: a price the owner hasn't agreed, a customer's phone number,
an API key pasted into a thread. Today the only protections are budgets, rate limits, loop detection and the
injection heuristics in `guards.py`. None of them lets the owner say "never do this" once and have it hold for
every agent, including agents the owner didn't write.

## Item and goal

MSG-23: "Plain-English owner rules checked on every outgoing envelope (e.g. never send price commitments)".
Verification: rule tests block a matching envelope and pass a non-matching one; rules are versioned and logged.

It serves the repo goal directly: the owner assigns work to many agents and trusts them to get it done. Rules move
the owner's few hard limits from "remember to review" to "can't happen", so the owner can review less.

## Goals

- The owner writes a rule as one sentence: `Never send price commitments`, `Don't share contact details`,
  `For sales-bot, never mention "refund"`.
- Every envelope an agent sends is checked before it is stored or delivered; a match is refused with a clear,
  rule-naming error the agent can act on (rephrase, or ask the owner).
- A sentence the messenger can't read is refused with the list of what a rule can name, so no rule silently
  matches nothing.
- The rule set is versioned; every change and every refusal is logged.
- Agents can read the rules that apply to them (`GET /v1/me/rules`) and stay inside them up front.
- Deterministic: no model calls, no network, no new dependency.

## Non-goals

- Understanding arbitrary sentences. Rules name a fixed topic or quote exact words.
- "Ask me before …" rules that hold an envelope for approval. That needs a held-envelope state in the bus and
  belongs with the Slack and Lark decision cards (MSG-05, MSG-06). Here an agent that is refused can ask the owner
  with `ask_human`, which is never blocked.
- Policy-as-code (OPA or Cedar, MSG-17). Owner rules are the plain-English front door; MSG-17 can compile them later.
- A Settings-page editor. The API comes first; the home page can call it in a follow-up.

## Design

```mermaid
flowchart LR
  A[Agent envelope] --> S[Bus.send]
  S --> G[Guards.check_send and cost caps]
  G --> R{check_owner_rules}
  R -- no rule broken, or ask_human --> ST[(stored and delivered)]
  R -- rule broken --> X[403 owner_rule: rule number, its words, masked match]
  X --> L[(settings: owner_rules_blocks, last 100)]
  O[Owner: POST /v1/observe/rules] --> P[parse_rule]
  P -- readable --> RS[(settings: owner_rules, version += 1)]
  P -- not readable --> E[422 bad_rule with the topic list]
  RS --> C[(settings: owner_rules_changes, last 50)]
  RS --> R
```

### Reading a rule

`parse_rule` accepts: an optional scope (`For <agent>,` or `For all agents,`), then `Never`, `Don't`, `Do not`,
`Must not` or `No agent may`, a verb (send, share, mention, say, include, promise, quote, reveal, post, ...), and
what must not go out:

- **Quoted words** (straight or curly quotes, up to 10 phrases): matched as whole words, case-insensitive.
- **A topic**, found by its names inside the clause, longest name first:

| Topic | Matches | Masked in logs |
|---|---|---|
| price commitments | a money amount together with a promise, quote, discount, deal or "final price" | no |
| prices | any money amount ($500, 200 EUR) | no |
| contact details | an email address, or a phone number with 9 or more digits | yes |
| payment details | a card number that passes the Luhn check, an IBAN, a labelled routing or account number, a sort code, a SWIFT code | yes |
| secrets | common API key and token formats (including this messenger's own `am_` tokens), private key headers, `password=...` | yes |
| links | an http or https link | no |

### Checking an envelope

`check_owner_rules(store, sender, env)` runs in `Bus.send` right after the cost caps, inside the send lock, only
for agent senders. It checks the subject, text, artifact links and the payload as JSON (first 100,000 characters).
The first broken rule refuses the envelope with `GuardError("owner_rule", ..., 403)` and one log entry: time,
rule-set version, rule, agent, thread, intent and the match (masked for sensitive topics, so the log never holds the
secret it stopped). `ask_human` envelopes skip the check. Messages from the owner aren't agent envelopes and aren't
checked.

### Storage and API

Three rows in the existing settings table: the rule set (`version`, `next_id`, `rules`), the change log and the
block log. No schema change. Endpoints (observer auth unless noted):

- `GET /v1/observe/rules`: rules with recent refusal counts, the version and the topic list
- `POST /v1/observe/rules` `{text, agent?}`: add (201), 422 if unreadable, 404 for an unknown agent
- `DELETE /v1/observe/rules/{id}`: remove
- `POST /v1/observe/rules/check` `{text, agent?}`: dry run, nothing logged
- `GET /v1/observe/rules/log`: changes and refusals
- `GET /v1/me/rules` (agent auth): the rules that apply to the calling agent

## Alternatives considered

- **A model classifies each envelope against the rule's sentence.** Reads any sentence, but adds latency and cost
  to every send, gives different answers run to run, and fails open when the model is down. Kept as a follow-up:
  a model can propose a rule's topic or phrases at write time, where a mistake is visible and cheap.
- **Hold instead of refuse.** Kinder to the agent, but needs a held state, a release path and UI. Refusal with
  `ask_human` as the way around gets the same outcome with no new state.
- **Put the rules in `Guards`.** Guards holds in-memory config; rules must survive restarts and be shared by every
  process, so they live in the store like caps and schedules.
- **A Bus mixin.** Would touch the `class Bus(...)` line that open PRs also change; a module function keeps the
  bus change to one import and one call.

## Testing

`tests/test_owner_rules.py`: parsing (topics, quoted phrases, agent scope, unreadable rules), each detector with
matching and non-matching text (including a card number that fails Luhn and "account settings"), refusal on the
bus with nothing stored, payload and subject checked, `ask_human` and owner messages allowed, per-agent scope,
unknown agent, versioning and both logs with masking, no rules means no change, and two API tests (CRUD, dry run,
401, and an agent refused over HTTP while it can read its rules).

## Risks

- **False positives** stop real work. Mitigations: the error names the rule and the match; the dry-run endpoint;
  `price commitments` needs both an amount and a commitment word; phone numbers need 9 digits; cards need Luhn.
- **False negatives**: a determined agent can spell a price in words or split a key. Rules are a guard rail for
  honest mistakes, not a security boundary against a hostile agent; scopes and signing remain the boundary.
- **Remote A2A callers** are agents too, so their envelopes are checked; an outside agent sending a link into a
  thread can be refused by a "Never post links" rule. That is the stricter reading of "every envelope".
- **Cost per send**: one settings read per agent envelope, and the regexes over at most 100,000 characters.

## Trade-offs and assumptions

- Refuse, don't hold (safer and reversible: nothing is stored, the agent can retry or ask).
- Rules apply to all agents unless scoped; the owner's own messages and `ask_human` are exempt (assumed: the owner
  wants agents to ask rather than go silent).
- A fixed topic list plus quoted phrases instead of free text (assumed: the owner's hard limits are mostly money,
  contact data, payment data, secrets and links).
- The first broken rule is reported, not all of them (shorter error; the dry run lists all).
- Logs keep the last 50 changes and 100 refusals in settings rows (assumed enough for a small team; the full
  history goes to Postgres with MSG-18).
- Rules are read from the store on each send instead of cached, so every process sees a change at once.

## Follow-ups

- Settings-page editor and a "refused by a rule" line on the home page.
- "Ask me before …" rules that hold the envelope and post a decision card (with MSG-05 and MSG-06).
- Model-assisted rule writing: suggest a topic or phrases for a sentence the parser can't read.
- Direction scopes (only envelopes leaving through A2A) and per-capability scopes.
- Compile owner rules into the policy engine of MSG-17.
