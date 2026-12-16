# Capability cards from A2A Agent Cards

Date: 2026-12-13 · Status: draft PR

## Problem

When `amsg a2a-proxy` brings a remote A2A agent onto the messenger, it keeps only each skill's `id`. A2A Agent Cards say much more about a skill: a name, a description, tags, example asks and the media types it accepts and returns. Throwing that away hurts twice:

- **Routing.** The router matches unaddressed asks to capabilities by name prefix (`text.write`, `code.task`). A remote skill called `draft-email`, tagged `writing`, never gets writing work, so the owner has to address it by name.
- **The owner can't see what an agent is for.** The home page shows a tile per agent with its kind and connection state, but not what it is good at.

## Goal and competitive gap

Make "who can do what" visible and usable, so an owner with many agents can just ask and the right one gets it.

- A2A's `AgentSkill` carries `id`, `name`, `description`, `tags`, `examples`, `inputModes`, `outputModes` ([a2a AgentSkill fields](https://docs.rs/a2a-lf/0.2.4/a2a/agent_card/struct.AgentSkill.html)). Most consumers use the card for discovery only.
- Multica gives each agent a profile with provider and runtime, and reusable "Skills" playbooks ([Multica README](https://raw.githubusercontent.com/multica-ai/multica/main/README.md)), but routing is by assignment, not by skill.
- Linear shows agent work by "Delegate" and on agent user pages ([Linear: AI agents](https://linear.app/docs/agents-in-linear.md)), but not what each agent is for.

Gap: nobody turns a vendor's Agent Card into both a routing signal and a plain-language "good at" line. That fits Messenger's month-1 goal, "useful to the owner every day", and month-3's shared registry of signed cards.

## Goals

- Keep each skill's name, description, tags, examples and modes as a **capability card** on the agent.
- Let the router give an unaddressed ask to a capability whose card's tags (or, failing that, words) match the type of work.
- Show "Good at: Writing" (with example asks on hover) on each agent tile.
- Export the cards back out in our own A2A Agent Card, so a round trip keeps them.

## Non-goals

- Fetching or refreshing remote cards on a schedule; the proxy reads the card at start-up, as today.
- Signed Agent Cards (A2A 1.0 signatures). That belongs with the shared registry (month 3).
- A model-based classifier. Tags and the existing keyword categories are enough to start.

## Design

```mermaid
flowchart LR
  R[Remote A2A agent] -- agent-card.json --> P[amsg a2a-proxy]
  P -- card_from_a2a --> C[AgentCard.capabilities + skills]
  C --> S[(store: card JSON)]
  S --> RT[router _matching_cap]
  S --> H[home: good_at]
  S --> X[our /a2a/... agent-card.json]
```

- `models.SkillCard`: `id` (one of the agent's capabilities), `name`, `description`, `tags`, `examples` (≤5), `input_modes`, `output_modes`. `AgentCard.skills` holds up to 32; a validator rejects cards for capabilities the agent doesn't have. Cards live inside the existing `card` JSON column, so no migration is needed and old rows load with `skills=[]`.
- `capability_cards.skills_from_a2a(card)`: accepts A2A 0.3 camelCase and 1.0 snake_case, falls back to the card's `defaultInputModes`/`defaultOutputModes`, sanitizes ids the same way the proxy did, de-duplicates and drops malformed entries.
- `router.skill_kinds(skill)`: types of work from the id and tags (by the existing category prefixes), else from the name, description and examples (by the existing keyword regexes). `_matching_cap` tries capability-name prefixes first (unchanged), then capability cards. Review capabilities still never take work.
- `capability_cards.plain(agent)`: a summary ("Writing, Research"), one line per capability, up to five example asks, and what it accepts and returns in words ("text", "PDF").
- `a2a.agent_card` exports names, descriptions, tags, examples and modes when a card exists, and the old generic entry otherwise.

## Alternatives considered

- **Map remote skill ids to our capability names at import** (e.g. rename `draft-email` to `text.write`). Simpler routing, but loses the remote id the proxy needs to call the right skill and confuses the remote agent's own logs.
- **Ask an LLM to classify each skill.** Better recall, but needs a key and a network call; out of scope for an offline core.

## Testing

`tests/test_capability_cards.py`: parsing (0.3 and 1.0 shapes, defaults, de-duplication, limits, junk), `skill_kinds`, card validation (model and HTTP 422), routing a writing ask to a skill tagged `writing` (and not to a bare id or a review skill), A2A export round trip, and the home page's `good_at`. The full suite and Pylint pass.

## Risks

- **Tag spam.** A remote agent could tag every skill with every category to win more work. The router still scores on track record, cost and load, so a bad agent loses work quickly; the owner can pause it. Tags are data, never instructions.
- **Text from the remote card is shown on the home page.** It is rendered as text nodes (`el()` never sets `innerHTML`), so it can't inject markup.
