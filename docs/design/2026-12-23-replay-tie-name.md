# Route replay: reject non-string offer names before the tie-break

Date: 2026-12-23

## Problem

`amsg route-replay --input FILE` replays routing decisions from a recorded JSON file.
`route_replay._choose` ranks each offer as a tuple `(score, -chance, name, agent)` and takes `min()`.
When two offers tie on score and chance, Python compares the third element, `offer.get("name") or offer["agent"]`.
Every other ranking feature is checked with `_number`, but the name is not. A recorded name such as `7`, `{}` or `[]`
makes `min()` raise `TypeError`, which the CLI does not catch, so the user sees a traceback instead of
`route replay: ...` and exit code 2.

## Change

Before ranking, `_choose` checks that the tie-break name (the offer's name, or its agent id when the name is missing
or empty) is a string, and raises `ValueError("invalid offer name in route '<id>'")` otherwise. The CLI already turns
`ValueError` into `route replay: <message>` and exit 2.

## Trade-offs

- Strict rejection rather than silently falling back to the agent id: this matches how the module treats other
  malformed features (it raises instead of guessing), and a wrong name type is a sign of a corrupt recording.
- The check runs for every offer, not only on ties, so a bad file fails the same way regardless of scores.
- Missing, `null` or empty names keep their old behaviour (fall back to the agent id).

## Tests

`tests/test_route_replay_offer_name.py`: non-string names on a tie raise `ValueError`; string names still break ties
alphabetically and missing names fall back to the agent id; the CLI prints `route replay: invalid offer name` with
exit 2 and no traceback.
