# Cost caps decide on unrounded spend

Status: proposed (draft PR) · Date: 2026-12-22 · Fixes a bug in MSG-07 (cost caps, `caps.py`)

## Problem

`cap_status` rounds `left_usd` to 6 decimals for display, and `check_spend` and `can_take_work` then
compared costs with that rounded value (plus a 1e-9 float tolerance). Rounding moves it by up to
$0.0000005, far more than the tolerance, so:

- **A cap could be passed.** $1.00 daily cap, $0.0000004 spent: `left_usd` shows 1.0, a $1.00 message is
  accepted and recorded spend becomes $1.0000004. The design promises "recorded spend never goes over a cap".
- **An exact fit could be refused.** $0.0000006 spent: `left_usd` shows 0.999999, and a message for exactly
  the $0.9999994 left is refused with "$1.00 left".
- **Status disagreed with checks.** $0.0000004 left: `capped` (decided on the raw value) is false, but
  `can_take_work` saw 0.0 and refused all work. So the router skipped the agent while claims, and the
  hand-off of its unclaimed work, treated it as not capped.

Sub-cent amounts are normal here: agents report the model cost of each message, and spend is summed as floats.

## Change

- `cap_status(..., exact=False)` and `spend_left(..., exact=False)` take an `exact` flag. With it,
  `left_usd` is the unrounded headroom (still floored at 0).
- `check_spend` and `can_take_work` pass `exact=True`, so every decision uses the same unrounded value
  that `capped` already used. The 1e-9 tolerance stays, for float noise only.
- What people and agents read is unchanged: the API, the home page and `route.spend_left_usd` still show
  6 decimals.

## Alternatives considered

- **Round to more decimals everywhere.** Shrinks the error but keeps comparing on a rounded value, and
  changes what every reader sees.
- **Round `left_usd` down.** Never shows more than is left, but still refuses exact fits, and turns float
  noise (0.29999999999999993) into a visible $0.299999.
- **A second, raw field in the API output.** Works, but puts an internal value into every caps response.

## Testing

`tests/test_cost_cap_rounding.py` (bus level, all four fail on main): a message that would pass a daily
cap by less than the rounding step is refused and not counted; an exact fit is accepted; just under a cap,
`capped` and `can_take_work` agree; the messenger-wide cap holds exactly too.

## Risks and follow-ups

- `cap_status`, `can_take_work` and `check_spend` are also changed by the open 80% cap-warning PR; the
  overlap is two lines and the resolution is to keep both (pass `exact=True` to its `cap_status` call in
  `can_take_work`, and keep the `exact` choice on the `left_usd` line).
- The refusal message formats money to cents, so it can read "costs $1.00 ... ($1.00 left)" when the gap
  is under a cent. Showing more digits there is a separate wording change.
