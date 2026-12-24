# Thread evals: refuse non-finite regression thresholds

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`Rules` decides when a before/after comparison counts as a regression. Its check for bad
thresholds was `min(max_success_drop, max_cost_rise, max_turns_rise) < 0`. NaN compares false with
everything, so `Rules(max_cost_rise=float("nan"))` was accepted, and later `signed < -limit` was
always false: a tenfold cost rise came back as verdict `same`. `inf` switched the check off the same way. `min_finished=nan` slipped past `min_finished < 1` too, and a boolean passed as a number.

Library callers of `compare_threads` got a silent "no regression". From the CLI,
`--max-cost-rise nan` reached the same state and only failed later, when the report (which echoes
the rules) hit `json.dumps(allow_nan=False)`, with "Out of range float values are not JSON
compliant": exit 2, but a message that doesn't name the flag.

## Change

`Rules.__post_init__` first requires every field to be a finite number (not a bool), and names the
field in the `ValueError`. The CLI already turns `ValueError` into exit 2, so `--max-cost-rise nan`
now prints `thread evals: max_cost_rise must be a finite number`.

The observer API (`GET /v1/observe/thread-evals`) takes no threshold parameters, so nothing changes
there.

## Trade-offs and assumptions

- `inf` is refused too. It could mean "never flag this metric", but the report could never print it
  (it is not valid JSON), so it never worked end to end. Turning one metric off can be a later,
  explicit option.
- Booleans are refused, matching `check_rows`, which already refuses a boolean cost or turn count.
- No change to the CLI parser: validating in `Rules` covers the CLI and library callers in one place.

## Tests

`tests/test_thread_eval_thresholds.py`: NaN, `inf` and `-inf` for every field, booleans, a
finite-rules sanity check, and the CLI's exit code and message for each threshold flag.
