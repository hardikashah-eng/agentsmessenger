# Coder example: check the run timeout before asking the human

Status: proposed (draft PR) · Date: 2026-12-24 · Scope: `examples/agents/coder.py`

## Problem

The coder example runs `claude -p` in a workspace after a human approves it. The payload's `timeout`
(seconds) was passed straight to `subprocess.run(timeout=int(...))` and never checked:

- The approval prompt read `Run Claude Code in <workspace> with: '<prompt>'?`. The human never saw how
  long the run could last, so approving a 5-minute run and a 31-year run looked the same.
- `timeout=-5` or `0` was approved, the workspace created, and `claude` started and killed at once.
- `timeout="abc"`, `NaN` or a list raised only after the human had approved and the workspace existed.
- `timeout=10**9` passed through: an approved run could hold the agent's worker for decades.
- `True` became a 1-second run, and `2.5` was silently truncated to 2.

## Change

- `run_timeout(payload)` checks the timeout first, before the workspace check, the approval and `mkdir`.
  Missing or `null` means the default, 900 s. A number, or a numeric string such as `"600"` (which worked
  before), must be more than 0 and at most `MAX_TIMEOUT_S` = 3600 s. Anything else is a `ValueError`,
  which the SDK turns into an error reply on the thread. Booleans are refused.
- The approval prompt now says `for up to 15 min` (or `90 s`) and passes `timeout_s` in the question's
  payload, so a viewer can show it as a field.
- The checked value is the one given to `subprocess.run`.

## Why 3600 s

The default is 900 s (15 minutes), so an hour is four times the default. It is also the window the SDK gives
the human to approve (`Task.confirm(timeout=3600)`), so no approved run can outlast the time it could have
waited for approval. A longer run is a code change to `MAX_TIMEOUT_S`, not a payload field.

## Trade-offs

- A cap in an example rather than in the SDK: other agents keep choosing their own limits.
- No environment override for the cap, to keep the example short; owners who need longer runs edit the constant.
- Fractional seconds are kept (2.5 s stays 2.5 s) instead of being truncated as before.

## Tests

`tests/test_coder_example.py` loads the example with `Agent.connect` replaced by a fake and a fake `claude`
first on `PATH`. Bad timeouts are refused with nothing asked, created or run; the prompt shows the default
and given timeouts; a declined run creates nothing; the checked timeout is the one enforced.
