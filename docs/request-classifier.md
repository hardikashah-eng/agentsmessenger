# Smarter task breakdown with a model (optional)

By default, task breakdown splits a big ask with fixed rules: a numbered or bulleted list, "..., then ...",
or semicolons. You can turn on a model-based classifier so it also splits asks written as ordinary
sentences ("look into X and turn it into a blog post") and labels each step's type of work (research,
writing, code, ...) for the router. If the model is off, slow, unreachable or gives an answer that doesn't
check out, the planner quietly uses the rules, as before.

It is **off** unless you set it up. Turning it on sends each big ask's text to the model endpoint you
choose; nothing else (agent results, memory, the agent list) is sent.

## Turn it on

Hosted, Anthropic:

```bash
export AMSG_CLASSIFIER=anthropic
export AMSG_CLASSIFIER_MODEL=claude-opus-5-5
export ANTHROPIC_API_KEY=...                 # or AMSG_CLASSIFIER_API_KEY
export AMSG_CLASSIFIER_USD_PER_MTOK_IN=4     # optional: prices, so the cost counts toward your daily cap
export AMSG_CLASSIFIER_USD_PER_MTOK_OUT=20
amsg serve
```

Any OpenAI-compatible endpoint (OpenAI, or a local vLLM / Ollama server, which keeps the text on your machine):

```bash
export AMSG_CLASSIFIER=openai
export AMSG_CLASSIFIER_MODEL=<model name your server serves>
export AMSG_CLASSIFIER_URL=http://127.0.0.1:8000/v1/chat/completions   # default: OpenAI's public endpoint
export AMSG_CLASSIFIER_API_KEY=...           # or OPENAI_API_KEY; may be empty for a local server
```

Other settings: `AMSG_CLASSIFIER_TIMEOUT_S` (default 8 seconds for the whole call),
`AMSG_CLASSIFIER_MAX_TOKENS` (Anthropic, default 1024), `AMSG_CLASSIFIER_EFFORT` (Anthropic: low, medium or high).
A setting that doesn't parse leaves the classifier off and logs a warning at startup.

## What you'll see

- `POST /v1/observe/plans/preview` and the plan's blackboard gain a `classifier` note: `used`, a `reason`
  (`ok`, or why the rules were used: `timeout`, `unknown_kind`, `not_json`, `spending_cap`, ...), the
  `model` and its `cost_usd`. Steps the model split carry a `kind`. The request text is never logged.
- The "Planner: split into N steps" message says "(by the request classifier)" when the model's split was used.
- Its cost counts toward the messenger's daily spending cap; when a call could go past the cap, it is skipped.
- Explicit steps (`steps` in the request) never call the model. `mode: parallel|sequential` still wins
  over the model's order. A preview calls the model too.

Design: [docs/design/2026-12-21-request-classifier.md](design/2026-12-21-request-classifier.md).
