# Quick add: free names for agents whose name is already at the length limit

Date: 2026-12-22 · Status: draft PR

## Problem

Quick add names a new agent after the app or the A2A Agent Card it found, and numbers it when that name is taken (`my-chatgpt`, `my-chatgpt-2`, ...). The numbering built each candidate as `slug(f"{base}-{i}")`, and `slug` cuts names to 64 characters, the limit on agent names. When `base` is already 64 characters long, which happens whenever a card's name is long (the card name is cut to 64 before numbering), every candidate is cut back to `base` itself. The loop never ends: the second quick add of such an agent spins forever in the request handler, holding a server worker and a CPU core, and the owner's page never answers. `amsg add <link>` hangs the same way on the owner's computer.

At 63 characters the number was cut off instead: the second agent got `base-` (a trailing dash, no number), and the third hung.

## Fix

`quick_add._unique` keeps the slugged base as a stem and, for each number, cuts the stem short enough that `-<n>` fits in 64 characters (dropping a dash or dot left at the cut), then appends the number. Short names are numbered exactly as before (`my-chatgpt-2`).

Every candidate ends in a different `-<n>`, so no two candidates are equal and the loop ends after at most `len(taken) + 1` tries. Every candidate starts with the stem's first character, which `slug` guarantees is a letter or digit, so the name still matches `AgentRecord.name`'s pattern.

## Trade-offs and assumptions

- A long name loses its last few characters to make room for the number (`...-assistant-for-f` becomes `...-assistant-for-2`). The alternative, refusing the add, would push the owner back to the tiles for no real reason.
- A base that `slug` would have ended with a dot or dash now numbers as `foo-2` rather than `foo.-2`. Neither form was relied on anywhere.
- 64 is written once, as `quick_add.MAX_NAME`, next to the other limits; `onboard.slug` still has its own literal. Sharing one constant across modules is a larger change than this fix needs.

## Tests

`tests/test_quick_add_long_names.py` resolves the same long-named A2A agent several times with the earlier names taken, and checks the names are new, at most 64 characters, valid agent names and keep their number. The resolver runs in a worker thread with a 5-second join, so on the old code the tests fail with "never finished" instead of hanging the suite.
