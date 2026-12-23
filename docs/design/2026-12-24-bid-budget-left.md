# Bid calls name the budget left, not only the full budget

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`submit_bid` refuses a bid above what is left of the thread's budget (`budget_usd - spent_usd`), and
`close_auction` ranks bids against the same amount. But the call for bids an invited agent receives carries
only `budget_usd`, the full budget, and the refusal says "the budget for this request is $5.00".

The opening request is counted on the thread before the auction opens (`Bus.send` adds its `cost_usd` to
`spent_usd`, then calls `open_auction`). So when the requester reports a cost on its request, every bid call
already overstates what a bid may ask. Reproduced at the bus level on `main`: budget $5.00, request cost
$1.00, bid $4.50 is refused with `422 over_budget` and the message "the budget for this request is $5.00".
An agent following the bid call does everything right and gets a refusal that contradicts it.

## Design

1. `MarketMixin.budget_left(t)`: `None` without a budget, otherwise `budget_usd - spent_usd`, never below 0,
   rounded to 6 places.
2. The bid call payload gains `budget_left_usd` next to the unchanged `budget_usd`.
3. When part of the budget is already spent, `submit_bid` refuses an over-budget bid with
   "only $4.00 of this request's $5.00 budget is left" (sub-cent amounts shown to 4 places). With nothing
   spent, the existing check and message still apply, and they are accurate then.

The code is unchanged (`over_budget`, 422) and the limit is the same, so no bid that was accepted before is
refused now.

## Alternatives

- Rewrite the existing refusal line. Cleaner, but open PR #43 rewrites the line right after it, so the two
  would conflict. The new check sits two lines above #43's hunks instead. Once #43 lands, the two checks can
  be folded into one.
- Put the budget left in `budget_usd`. Changes the meaning of a field clients already read.

## Testing

`tests/test_bid_budget_left.py` (bus level): bid calls show $4.00 left of $5.00; a $4.50 bid is refused with a
message naming both; a bid of exactly $4.00 is taken; a sub-cent remainder is shown exactly; with nothing spent
and with no budget the behaviour is as before. All four fail on `main`.

## Trade-offs and assumptions

- Two `over_budget` checks for one rule until #43 lands (see Alternatives).
- `budget_left_usd` is a snapshot when the call goes out; later thread costs can lower it before the auction
  closes, as they can today.
- Assumes `spent_usd` never goes negative (message costs are 0 or more).
