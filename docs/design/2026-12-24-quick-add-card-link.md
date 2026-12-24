# Quick add: a link to an Agent Card adds the agent, not the card file

Status: proposed (draft PR) · Date: 2026-12-24 · Follows: 2026-12-19-quick-add.md

## Problem

Quick add (`POST /v1/observe/quick-add` and `amsg add <link>`) reads an A2A Agent Card for a pasted link and
uses the link as the agent's address (`remote_url`). The address becomes the `amsg a2a-proxy <remote_url>`
command and, once the proxy registers, the agent's `a2a_url`.

The A2A spec publishes a card at `/.well-known/agent-card.json` (older: `agent.json`), so the link most
people have in hand is the card's own address. Quick add accepts it: `card_urls` tries a `.json` link
itself first, finds the card, and reports success. But `remote_url` is then the card file:

    amsg add https://agents.example.com/.well-known/agent-card.json
    -> amsg a2a-proxy https://agents.example.com/.well-known/agent-card.json --name research-desk ...

`A2AClient.card()` still finds the card (it falls back to the site root), so the proxy starts and registers
without a complaint, but every JSON-RPC call (`message/send`, `tasks/get`) is POSTed to the static card
file. Every request the owner sends to that agent fails.

## Change

`quick_add.agent_endpoint(link)`: when the pasted link's path contains a `/.well-known/` segment, the
agent's address is everything before it, without the query or fragment (they belonged to the card file).
Any other link is used exactly as before (`link.rstrip("/")`). The card's own `url` field is still never
used, so a card from a stranger can't point the proxy somewhere the owner didn't paste.

    https://agents.example.com/.well-known/agent-card.json           -> https://agents.example.com
    https://friend.example.com/a2a/writer/.well-known/agent-card.json -> https://friend.example.com/a2a/writer
    https://agents.example.com/research                               -> https://agents.example.com/research (unchanged)

`card_url` still says where the card was read.

## Trade-offs and assumptions

- Assumes an agent's card under `/.well-known/` describes the agent served at the path the `.well-known`
  directory sits under. That is the A2A convention, and the same one `A2AClient.card()` already relies on
  when it looks for `<url>/.well-known/agent-card.json`.
- A `.json` link outside `/.well-known/` (for example `https://x.example.org/cards/a.json`) is left as it
  was: nothing in the link says where the agent lives, and the card's `url` is deliberately not trusted.
  Such an agent still gets the card file as its address. A follow-up could ask the owner for the address
  (or offer the card's `url` for confirmation) instead of guessing.
- No data migration: agents already added from a card link keep their stored `a2a_url`; the owner re-runs
  `amsg a2a-proxy` with the site address.

## Tests

`tests/test_quick_add_card_link.py`: card links in several shapes (root, nested `/a2a/<name>`, `agent.json`,
port, query/fragment, trailing slash) resolve to the agent's address; other links are unchanged; an
`A2AClient` built from the result POSTs to the agent, not the card; `amsg add <card link>` prints a working
`amsg a2a-proxy` command.
