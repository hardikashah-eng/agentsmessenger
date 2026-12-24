# OAuth consent: guess the agent kind from whole words

Date: 2026-12-24. Status: proposed (draft PR).

## Problem

When a remote MCP app connects over OAuth, `oauth._guess_kind` reads the app's
self-chosen `client_name` to pick a default agent kind for the consent page. It
matched brand words as substrings, so any name that merely contained "dot", "meta"
or "muse" was taken for ChatGPT Dots or Meta Muse: "Metabase", "Metadata sync",
"Museum guide" and "Amused bot" became `muse`; "Anecdote", "Dotnet tool" and
"Polydot" became `dots`.

The guess is not cosmetic. `GET /oauth/authorize` uses it to pre-fill the newest
agent of that kind that has never connected, the one the owner just made in
"Connect an agent" for ChatGPT or Muse. So a Metabase connector's consent page
offered the waiting ChatGPT agent's name, and one click on Allow would give
Metabase that agent's identity and tokens. It also set the default kind (and the
`my-<kind>` name) for a new agent to the wrong product.

## Change

`dot`/`dots`, `muse` and `meta` now match only as whole words, bounded by anything
that is not a lowercase letter or digit (spaces, punctuation, `-`, `_`, start and
end). `chatgpt`, `openai`, `gemini` and `google` stay substring matches: they are
distinctive and appear glued into names like "ChatGPTConnector".

## Trade-offs and assumptions

- Glued names lose the guess: "MetaMuse" or "MetaAI" now fall back to
  `remote-mcp`. The owner can still pick the kind on the consent page, and an
  unrelated app being handed an existing agent is the worse mistake.
- Only the default kind and pre-fill change; nothing already connected moves.
- The name is the client's own claim and can still be chosen to say "ChatGPT";
  the consent page shows the redirect host for that. This change does not make
  the guess trustworthy, only less often wrong for honest apps.

## Tests

`tests/test_oauth_guess_kind.py`: names with a brand inside another word fall
back to `remote-mcp`; whole-word brand names keep their kind; and an end-to-end
consent page for "Metabase" no longer pre-fills a waiting Dots agent while
"ChatGPT" still does (the last needs FastAPI and runs in CI).
