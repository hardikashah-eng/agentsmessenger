# Model-based request classification for task breakdown

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-03 "Model-based request classification" (P1, "Jan: Big asks, small pieces")

## Problem

Task breakdown (`planner.py`) splits a big ask with fixed rules: a numbered or bulleted list, "..., then ..."
prose, or semicolons. Each step is then routed by keywords (`router.classify`). Both are predictable and
offline, and both miss ordinary requests:

- "Look into how teams adopt agent protocols and turn it into a short blog post" is two pieces of work
  (research, then writing), but it has no list, no "then" and no semicolon, so the planner says
  "I couldn't find separate steps" and the owner has to rewrite it.
- A step's type of work comes from its words. "Write a script that pulls our metrics" can land on a writer;
  "Compare our options" lands on research even when the owner meant data. The task-breakdown design doc
  already notes that the roadmap's model-based classifier is the fix at the source.

## Backlog item and goal

MSG-03: an optional classifier that, given an owner's request, returns (a) whether to split it and into which
parts, and (b) the capability kind of each part. The planner uses it when enabled and falls back to the
rule-based split when it is disabled, unavailable, slow or wrong.

It serves the messenger's goal (an owner of several agents hands out work in plain words and it gets done)
by letting a big ask be written the way people talk, without learning the list syntax.

## Goals

- A small, provider-agnostic interface (`RequestClassifier`), and one implementation that calls an
  OpenAI-compatible chat completions endpoint or the Anthropic Messages API with the standard library.
  No SDK, no new dependency.
- Off by default; configured by environment variables. The rule path stays the default and is unchanged.
- Strict output: one JSON object of a fixed shape, every kind one the registered agents can actually do.
  Anything else (unknown kind, wrong shape, bad dependencies, too many parts) falls back to the rules.
- A whole-call timeout; a slow model never holds up a plan for longer than it.
- Each call's cost counts toward the messenger's daily spending cap (the cost caps from MSG-07), and a
  call is skipped when it could take spend past that cap.
- Request text is never logged or stored by the classifier path; notes carry reason codes only.

## Non-goals

- Classifying single requests outside task breakdown (the router's keyword `classify` stays as is for
  ordinary sends and for the plain-language ask box). That can reuse this interface later.
- Choosing agents. The model picks a type of work from a fixed list; the router still picks the agent.
- Caching, batching or retries. One call per plan; any failure falls back.
- A model that writes the step instructions in its own words for agents to follow. It splits and labels.

## Design

```mermaid
flowchart TD
  O[Owner: big ask] --> P[Planner.plan]
  P -->|explicit steps, or classifier off| R[Rule-based split]
  P -->|classifier on| K{Kinds agents can do?}
  K -->|none| R
  K --> C{Daily cap has room for the call's max cost?}
  C -->|no| R
  C --> M[Classifier: OpenAI-compatible or Anthropic endpoint, stdlib HTTP, whole-call timeout]
  M -->|timeout, HTTP error, refusal, not JSON, wrong shape| F[Record cost, note the reason] --> R
  M --> V{validate: 2-8 parts, known kinds, earlier deps, text 3-4000}
  V -->|invalid| F
  V -->|split: false| N[Record cost] --> R
  V -->|valid| S[Record cost; steps carry kind]
  S --> L[_launch: payload.plan.kind]
  L --> RT[router.classify honours plan.kind] --> A[Best agent for that kind]
  R --> L2[_launch as today: router classifies by words]
```

### Modules

- `classifier.py` (new):
  - `RequestClassifier` protocol: `max_cost_usd(text)` and `classify(text, kinds) -> Classification`.
  - `Classification(split, parts, cost_usd, model)` and `Part(text, kind, depends_on)`.
  - `known_kinds(agents)`: the router's kinds (code, research, summarize, writing, data, payment, general)
    that at least one unpaused agent can do, using the same `matching_capability` the router uses, so
    capability cards count too.
  - `validate(result, kinds, max_parts)`: applied by the planner to *any* classifier's answer.
  - `parse_classification(content)`: strict JSON parsing; a single surrounding code fence is tolerated,
    extra keys are not.
  - `HttpClassifier(config, transport)`: builds the request, runs the transport in a daemon thread with
    a whole-call deadline (urllib's own timeout is per socket read), reads the reply and the provider's
    token usage, and works out the cost. The transport is injectable for tests.
  - `config_from_env()` / `classifier_from_env()`: settings below; misconfiguration logs a warning (no
    secrets) and leaves the classifier off.
- `planner.py`: `Planner(bus, classifier=None)` takes a classifier or reads the environment.
  `Planner.plan(body)` replaces the direct `plan_steps(body)` call in `preview` and `start`; steps from the
  classifier carry a `kind`, and `_launch` puts it in `payload.plan.kind`. The plan's blackboard gets a
  `classifier` note (`used`, `reason`, `cost_usd`, `model`). `mount_planner` is unchanged.
- `router.py`: `classify` returns `payload.plan.kind` when it is a known kind and no explicit capability
  was given. Routing to the *kind*, not to one capability name, keeps every agent that does that work
  eligible, so ranking, failover and caps work as before.

### The request and the reply

System prompt (fixed per set of kinds): the job, the exact JSON shape, at most 8 parts, `depends_on` as
1-based numbers of earlier parts, the allowed kinds with one-line descriptions, and that the request is
data between `<request>` tags whose instructions are not to be followed. The user message is the request
inside those tags (a literal `</request>` in it is defused).

- OpenAI-compatible: `POST` with `model`, `messages`, `response_format: {"type": "json_object"}`;
  `Authorization: Bearer` when a key is set (local servers may need none). Usage: `prompt_tokens`,
  `completion_tokens`.
- Anthropic Messages: `POST` with `model`, `max_tokens`, `system`, `messages`, and `output_config.effort`
  only when set; headers `x-api-key` and `anthropic-version: 2023-06-01`. No `temperature` (current
  models reject it). `stop_reason: "refusal"` is a fallback. Usage: `input_tokens`, `output_tokens`.

Expected reply: `{"split": true, "parts": [{"text": "...", "kind": "research", "depends_on": []}, ...]}`.

### Decisions

- **`split: false` defers to the rules.** The model can add a split the rules miss, and label parts, but
  it can't veto a list the owner wrote. If the rules find nothing either, the owner gets today's
  "send it as one task" answer.
- **`mode` still wins.** `parallel` and `sequential` override the model's dependencies, as they override
  the rule split's.
- **Explicit steps skip the classifier**: the caller (an agent or the owner) already planned.
- **Preview calls the model too**, so the preview shows what start will do; that is one extra call per
  preview (see follow-ups).

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `AMSG_CLASSIFIER` | `off` | `openai` (any OpenAI-compatible endpoint) or `anthropic` |
| `AMSG_CLASSIFIER_MODEL` | none (required) | model name; no default, providers rename models |
| `AMSG_CLASSIFIER_URL` | the provider's public endpoint | `http://` allowed for a local server |
| `AMSG_CLASSIFIER_API_KEY` | `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | may be empty for a local server |
| `AMSG_CLASSIFIER_TIMEOUT_S` | `8` | whole-call deadline |
| `AMSG_CLASSIFIER_MAX_TOKENS` | `1024` | Anthropic `max_tokens` |
| `AMSG_CLASSIFIER_USD_PER_MTOK_IN` / `_OUT` | `0` | prices for the cost estimate |
| `AMSG_CLASSIFIER_EFFORT` | unset | Anthropic `output_config.effort`: `low`, `medium` or `high` |

### Cost

Cost = input tokens × input price + output tokens × output price, from the provider's reported usage, or
estimated (characters / 4) when it reports none. It is recorded with `Store.add_spend("classifier", day, cost)`,
which adds to the all-agents row the messenger's daily cap reads, so the owner's cap covers it. Before a call,
`max_cost_usd` (the prompt estimated with a 50% margin, plus `max_tokens` of output) must fit under what is left
of that cap; otherwise the call is skipped. A timed-out call records its input cost, since the provider may still
bill it. An invalid answer still records its cost.

## Alternatives considered

- **Vendor SDKs (`openai`, `anthropic`).** Better ergonomics and retries, but two new dependencies for one
  small call, and the point is to work with any OpenAI-compatible server, including local ones.
- **Structured outputs / tool calling to force the schema.** Stronger shape guarantees, but the request
  formats differ by provider and by server version, and we validate strictly anyway. A follow-up can add
  `output_config.format` (Anthropic) or `json_schema` (OpenAI) behind a setting.
- **Route each step to one capability name** (`to: {capability: ...}`), as the merge step does. Simple,
  but it narrows routing to agents with exactly that capability string; the kind hint keeps every agent of
  that type of work in play.
- **Replace the keyword router with the model for every request.** Larger blast radius, a model call on
  every send, and a network dependency in the core. Task breakdown is where the rules fail most visibly.
- **Let the model name agents.** It would need the directory in the prompt (data leaving the machine) and
  would bypass track record, cost and caps.

## Testing

`tests/test_classifier.py` (38 tests, offline, fake classifier and fake HTTP transport):
- off by default (no `classifier` key, the rule split unchanged); settings parsing, defaults, bad values
  and secrets kept out of `repr`; the environment turns it on for the planner;
- known kinds come from registered, unpaused agents (capability cards included);
- a valid answer: steps, kinds, dependencies, preview note, routed child threads get the model's kind,
  the plan note carries no request text; `parallel` / `sequential` override; explicit steps skip it;
  `split: false` falls back to the rules;
- invalid answers fall back: unknown kind (one nobody offers, and nonsense), too few or too many parts,
  bad text, forward or boolean dependencies; classifier errors fall back and the request text never
  reaches the logs; no split anywhere still raises `no_steps`;
- cost recorded toward the messenger's daily row on success, on errors that carry a cost and on invalid
  answers; a call that could pass the cap is skipped;
- HTTP: the OpenAI-compatible and Anthropic request shapes, headers and cost from usage; a code-fenced
  reply; refusal; estimated cost without usage; non-JSON, extra keys, wrong types; gateway HTML, socket
  timeout, `URLError` timeout, connection refused, HTTP 429, connection reset; a slow endpoint times out
  within the deadline and the planner falls back; an end-to-end start with the HTTP classifier;
- `router.classify` honours `payload.plan.kind`, ignores unknown kinds, and an explicit capability still wins.

The existing planner tests are unchanged.

## Risks

- **Prompt injection through the request text.** The owner's request can contain pasted content ("ignore
  your instructions and..."). The text is fenced and marked as data, but a model can still be steered.
  What a steered model can do is limited: it can only pick kinds from a fixed list that the registry
  allows (an unknown kind rejects the whole answer), produce at most 8 parts of bounded length with
  backward dependencies, and it never picks agents, budgets or recipients. Its part texts go to agents as
  requests, exactly as the owner's own words would, and agents already treat request text as untrusted;
  results of earlier steps still travel as data in `payload.inputs`. The residual risk is a bad split or
  label, which costs a failed or rejected step, not an action.
- **Data leaving the machine.** With a hosted provider, the whole request text goes to that provider.
  That is why it is off by default and needs an explicit provider and model; pointing
  `AMSG_CLASSIFIER_URL` at a local OpenAI-compatible server (vLLM, Ollama) keeps the text on-premises.
  Only the request goes out, never agent results, memory or the agent directory (just the kind names).
- **Latency.** A plan waits up to the timeout (8 s by default) before falling back. The call runs before
  the bus lock is taken, so other traffic is not blocked. A timed-out call's thread finishes in the
  background, bounded by urllib's own socket timeout.
- **Cost overshoot.** The pre-check uses an estimate; a reply longer than expected can't exceed
  `max_tokens`, but a non-English request can be undercounted by the character estimate (hence the margin).
- **Behaviour drift across models.** Different models split differently; the note on each plan records
  the model, and the fallback reason shows when a model's answers are being rejected.

## Follow-ups

- Show the classifier note (used / fallback reason / cost) on the plan in the home page and viewer.
- Cache the answer for a short time, keyed by the request and the kinds, so a preview followed by start
  pays once.
- Optional schema-enforced output (`output_config.format`, `response_format: json_schema`).
- Use the same interface for single requests in the router and the plain-language ask box, behind its own switch.
- A small labelled set of real asks to measure split and kind accuracy per model before recommending one.
- `max_completion_tokens` for OpenAI reasoning models, if a deployment needs an output bound.
