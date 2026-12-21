# Thread evals: score recorded work on outcome, cost and turns

Status: proposed (draft PR) · Date: 2026-12-21 · Backlog: MSG-10 "Thread replay and evals on outcome, cost and turns"

## Problem

The owner of several agents changes how work is handed out: a new agent, a new routing preference, a
cap, a different reviewer. Today there is no plain way to tell whether that made things better. The
messenger records every thread, but the numbers that matter (did the work get done, what did it cost,
how much back-and-forth did it take, how often did the owner have to step in) are spread across the
thread state, the review history, the spend total and the envelopes.

`amsg route-replay` (already on main) answers a narrower question: which agent each routing policy
*would* have picked for the same recorded decision. It can't say how the work actually went over a
whole thread, and it can't compare last week with this week.

## Backlog item and goal

MSG-10, "Thread replay and evals on outcome, cost and turns". Verification in the sheet: replay gives
the same routing decisions (covered by route-replay); validation: a routing change is compared on
recorded threads before release.

This PR builds the evals half. It serves the repo goal (an owner hands out work, agents take it and get
it done) by giving the owner, and CI, one report that says whether the agents are getting work done,
at what cost and with how many turns, per agent and per type of work, and whether a change made that
better or worse.

## Goals

- Score recorded threads, read-only: success rate, checked rate (approved by a reviewer or the owner),
  failure rate, mean and median cost, cost per successful thread, mean and median agent turns, how often
  the owner had to step in, reassignments and review rounds. Overall, per agent and per type of work.
- Compare two sets of threads (a saved baseline, or before and after a time) and give a verdict:
  `better`, `worse`, `same`, `not_enough_data` or `not_comparable`, with the reason and the thresholds.
- Correct for a change in the mix of work, so a week with more hard coding tasks doesn't read as a
  routing regression.
- A CI gate: `--fail-on-regression` exits 1 on `worse`.
- Never touch a live database: the file is opened read-only and copied with SQLite's backup API.
- No new dependency, no network, no clock: same input, same report.

## Non-goals

- Re-running work or asking agents again. Nothing is sent. What another agent would have done stays a
  question for route-replay, which already refuses to invent counterfactual outcomes.
- Statistical significance tests. The gate uses minimum sample sizes and thresholds the owner can read
  and change; a confidence interval is a follow-up.
- A home page view. The API is there; the page is a follow-up, kept out to avoid clashing with the open
  plan-tree PR that edits `home.html`.
- Bisecting a bad thread step by step (ROADMAP phase 4, "thread replay and bisect").

## Design

```mermaid
flowchart LR
  DB[(messenger SQLite)] -->|read-only backup copy| C[(temp copy)]
  C --> S[store_snapshots: one small record per thread]
  S -->|--dump| J[baseline.json]
  S --> SC[score_threads: overall, by agent, by type of work]
  J --> CMP
  S --> CMP[compare_threads: mix-adjusted deltas, verdict]
  CMP -->|--fail-on-regression| CI{exit 1 if worse}
  API[GET /v1/observe/thread-evals] --> S
```

New module `src/agentsmessenger/thread_evals.py`; two lines in `server.py`, a subcommand in `cli.py`.

**Snapshot.** One dict per thread: `id`, `kind`, `agent` (owner, else the assigned agent, by name),
`outcome`, `cost_usd` (the thread's `spent_usd`), `turns`, `human_turns`, `reassignments`,
`review_rounds`, `plan`, `created_at`. Snapshots are plain JSON so a baseline can be saved, diffed and
checked into a repo.

- `outcome`: `approved` when the thread is done and its review was approved or the owner closed it
  (`overridden`); `done` when it closed without a review; `failed`; `open` for anything unfinished.
- `turns`: agent envelopes after the opening ask. The ask starts the work; system notes are not turns.
- `human_turns`: the owner's envelopes after the ask, plus every `ask_human`.

**Scores.** Only finished threads (approved, done, failed) feed rates, cost and turns: an open
thread's cost and turns are not final. Open threads are still counted. A rate with nothing finished is
`null`, never 0. Plan parent threads are skipped (their steps are threads of their own and are scored
there), so a split request is not counted twice.

**Comparison.** Per type of work, both sides are scored. The mix-adjusted figure weights each type of
work by the *baseline's* count of finished threads, over the types both sides finished. Changes are
the success-rate difference (absolute) and the relative rise in mean cost and mean turns. A rise from
a zero-cost baseline is not computed. The verdict, in order:

1. `not_enough_data` if either side has fewer than `min_finished` (20) finished threads.
2. `not_comparable` if the shared types of work cover less than `min_coverage` (50%) of the baseline.
3. `worse` if success dropped more than 5 points, or mean cost or mean turns rose more than 20%.
4. `better` if one of them moved past its threshold the good way and none the bad way.
5. `same` otherwise.

**Surfaces.**

- `amsg thread-evals --db FILE | --input FILE [--dump] [--baseline FILE | --split-at TIME] [--fail-on-regression]`
  and threshold flags. Exit 0, 1 (regression, only with the flag) or 2 (bad input).
- `GET /v1/observe/thread-evals?limit=200&split_at=TIME`, observer only.

## Alternatives considered

- **Extend route-replay.** It works per routing decision and refuses to score outcomes it didn't
  observe. Thread-level scores are a different unit; mixing them would blur that careful contract.
- **Read SQL directly, like route-replay.** Faster on big databases, but it would duplicate the
  thread JSON layout. Going through `Store` reuses the models and their parsing; the cost is a copy of
  the file, which is cheap at the sizes one owner has.
- **Compare raw rates only.** Simple, but a shift in the work mix (more coding asks this week) would
  look like a routing regression. The mix-adjusted figures fix the most common confounder; raw figures
  are still in the report.
- **A significance test (e.g. two-proportion z-test).** Better on large sets; harder to read for the
  owner and fragile on the small sets one owner has. Thresholds plus minimum sizes are readable;
  intervals are a follow-up.

## Testing

`tests/test_thread_evals.py`, no network, no clock (every time is fixed in the test):

- Outcome mapping for every state and review status.
- Scores on hand-made snapshots: open threads and plan parents left out of rates, cost per success,
  `null` rather than 0 when nothing finished, the same report for the same input.
- Fail-closed validation: duplicate ids, unknown outcome, negative, NaN or boolean cost, fractional turns,
  bad time.
- Comparison: not enough data, a success drop past the threshold (and a looser rule letting it pass),
  cost and turns rises and falls, a zero-cost baseline, a mix shift that raw rates would call a
  regression, no shared type of work, splitting by time with and without a zone.
- A real `Bus` and `Store`: turns after the ask, cost, the three outcomes; reading the database file
  leaves every existing file byte-for-byte unchanged (SQLite may add its empty -wal and -shm files beside a WAL database).
- CLI: report-only by default, exit 1 with `--fail-on-regression`, thresholds from flags, `--dump`,
  exit 2 with a message on bad input.
- Observer API: 401 without the token, scores, split, 422 on a bad time (needs FastAPI's TestClient).

## Risks

- **Large databases.** Each report reads up to 2,000 threads and 10,000 envelopes per thread through
  the store. For one owner that's fine; a team-sized store wants SQL aggregation (follow-up).
- **Turn counts depend on agents' habits.** An agent that posts more progress notes has more turns.
  That is real back-and-forth for the owner to read, but compare like with like (same agents) when
  judging a routing change.
- **Observational data.** Two sets of threads differ in more than routing. The mix adjustment covers
  type of work only; the report says so in `limitations`.

## Trade-offs and assumptions

- Defaulted: a comparison is report-only unless `--fail-on-regression` is passed, so nothing starts
  failing builds until the owner opts in. Reversible by adding the flag.
- Defaulted: thresholds 20 finished threads per side, 50% coverage, 5-point success drop, 20% cost and
  turns rise. Chosen so a small owner's week gives `not_enough_data` rather than a false alarm; all are
  flags.
- Assumed: `spent_usd` on a thread is the cost to score (it is what agents report and caps use).
- Assumed: a thread the owner closed while a review was pending counts as approved (`overridden`), as
  the router already treats it.
- Assumed: plan parents should be skipped, not scored, because their steps are separate threads.
- The CLI copies the database to a temporary folder to read it with the normal store; the copy is
  deleted at the end.

## Follow-ups

- Home page card: this week against last week, per agent, with the verdict in words.
- Confidence intervals on the rates, and SQL aggregation for large stores.
- Tie into route-replay: report how often a replayed balanced policy matches the recorded pick.
- Thread replay and bisect for incident review (ROADMAP phase 4).
- Export the snapshots as OpenTelemetry attributes once MSG-19 lands.
