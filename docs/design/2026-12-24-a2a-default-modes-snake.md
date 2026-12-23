# A2A card import: read card-level default modes in snake_case too

Date: 2026-12-24 · Status: draft PR

## Problem

`capability_cards.skills_from_a2a` turns a remote Agent Card's skills into capability cards. Its docstring says it
takes A2A 0.3 camelCase and the snake_case that 1.0 cards may use, and at skill level it does: `inputModes` or
`input_modes`. The card-level fallback did not: it read only `defaultInputModes` and `defaultOutputModes`. A card
that spells them `default_input_modes` / `default_output_modes` imported every skill without media types unless the
skill listed its own, so the directory, the "good at" summary and the A2A card the messenger republishes for that
agent all lost what the agent takes and returns.

## Change

`skills_from_a2a` reads each card-level default once, camelCase first and snake_case second, the same order the
skill-level fields use, and uses it as the fallback for every skill. Nothing else changes.

## Trade-offs and assumptions

- When a card carries both spellings, camelCase wins, matching the skill-level rule. Mixing them is unusual; the
  choice only needs to be consistent.
- An explicitly empty or missing skill-level list still falls back to the card defaults, as before (`or`).
- From memory: A2A 1.0's JSON uses camelCase field names, and proto3 JSON parsers also accept the original
  snake_case field names, which is why some 1.0 producers emit snake_case. Not re-checked against the spec text.

## Not done

- Other card fields read only in one spelling (for example interface lists) are left to the open PRs that touch
  card discovery.
