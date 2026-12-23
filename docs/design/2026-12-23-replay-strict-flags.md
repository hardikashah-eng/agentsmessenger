# Route replay: strict online/exact flags

## Problem

`amsg route-replay --input FILE` ranks recorded offers with the same `worker_value` formula the live
router uses. `_choose` validated the numeric features (cost, pass chance, ETA ratio, load) with `_number`,
but passed the recorded `online` flag and the `exact` flag (from the offer's `replay` metadata, or the
route-level `exact`) straight through. `worker_value` uses them by truthiness, so a recorded
`"online": "false"` counted as online and `"exact": "false"` earned the exact-match discount. A recorded
offline worker could then win a replayed decision over an online one, and the report would look valid.

## Change

`_choose` now requires both flags to be JSON booleans after defaults are applied and raises
`ValueError("invalid online/exact flags in route …")` otherwise. The CLI already turns `ValueError` into
`route replay: …` and exit code 2. A missing `online` still means offline and a missing `exact` still means
no exact match, as before.

## Why reject rather than coerce

- It matches how every other ranking feature in the file is handled: bad input fails loudly.
- The live router and `load_routes` only ever record real booleans, so no genuine recording is rejected.
- Coercing strings (`"false"`, `"0"`, `"no"`) would mean picking a vocabulary and silently guessing at
  anything outside it; a replay that quietly guesses is worse than one that refuses.

## Trade-offs

- Hand-edited snapshots that used `0`/`1` or `null` for these flags now fail instead of being read by
  truthiness. The error names the route so the file can be fixed.
- The check sits next to the existing feature validation and does not touch the tie-break line that
  PR #144 edits.
