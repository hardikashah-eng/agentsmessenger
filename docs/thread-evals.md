# Thread evals

Score recorded threads on three things: did the work get done, what did it cost, and how many turns it
took. Then compare two sets, for example before and after you changed how work is routed.

```sh
amsg thread-evals --db agentsmessenger.db                       # scores: overall, per agent, per type of work
amsg thread-evals --db agentsmessenger.db --dump > before.json  # keep a baseline
amsg thread-evals --db agentsmessenger.db --baseline before.json
amsg thread-evals --db agentsmessenger.db --split-at 2026-12-15T09:00:00Z
amsg thread-evals --db candidate.db --baseline before.json --fail-on-regression   # in CI
```

The database is opened read-only and copied, so you can run it next to a live server. Nothing is sent.

The same report is at `GET /v1/observe/thread-evals?limit=200&split_at=...` with the observer token.

## What is scored

- **Outcome**: `approved` (a reviewer or you approved it), `done` (closed without a review), `failed`,
  or `open` (still going). Success rate counts approved and done; checked rate counts approved only.
- **Cost**: what agents reported spending on the thread. Also cost per successful thread.
- **Turns**: messages agents sent after the opening ask. Also how often you had to step in
  (`human_touch_rate`), reassignments and review rounds.

Open threads are counted but left out of rates, cost and turns until they finish. Threads that split a
big ask into steps are skipped; each step is scored as its own thread.

## Comparing

The verdict is `better`, `worse`, `same`, `not_enough_data` or `not_comparable`, with the reason.
Figures are adjusted for the mix of work, so a week with more hard coding asks doesn't read as a routing
regression. Defaults, each a flag:

| Rule | Default | Flag |
| --- | --- | --- |
| Finished threads needed on each side | 20 | `--min-threads` |
| Largest success-rate drop | 5 points | `--max-success-drop 0.05` |
| Largest rise in mean cost | 20% | `--max-cost-rise 0.2` |
| Largest rise in mean agent turns | 20% | `--max-turns-rise 0.2` |

Exit codes: 0 report printed, 1 regression with `--fail-on-regression`, 2 bad input.

To see which agent each routing policy would have picked for the same decision, use
[route replay](route-replay.md).
