# Read "$1,500" as a $1,500 budget in the assign box

Status: proposed · Date: 2026-12-24 · Type: bug fix

## Problem

The home page's "Ask your agents" box (`plain_ask.understand`, used by `POST /v1/observe/ask/preview` and
`POST /v1/observe/ask`) reads a budget from phrases like "under $2" or "budget of 3 dollars". Its `BUDGET`
pattern stopped the amount at the first character that wasn't a digit or a decimal point, so:

| Text | Read on main |
| --- | --- |
| "budget of $1,500" | Up to $1.00 |
| "up to $12,000.50" | Up to $12.00 |
| "under $2k" | Up to $2.00 |
| "under $5 thousand" | Up to $5.00 |
| "under $1.500" | Up to $1.50 |

The task is then sent with that budget. Reproduced on main: with an agent `coder` priced at $40,
`send("@coder build the checkout page, budget of $1,500")` raises "coder's price is over the budget you gave";
without a named agent the router finds nobody within $1. A thread that does start has a $1 budget, so the
agents' messages are refused as over budget.

## Fix

- `THOUSANDS` finds amounts with thousands separators ("$1,500", "1,500 dollars") and `understand` drops
  their commas before reading the budget, so "budget of $1,500" is $1,500.
- `BUDGET` no longer matches an amount that continues: more digits after a "." or "," ("$1.500", "$1,50"),
  or a multiplier ("k", "m", "bn", "thousand", "million", "billion"). Those are left unread, so the preview
  shows no budget line and the words stay in the task text, as for any other phrase the box doesn't know.

## Trade-offs and assumptions

- "$2k" and "$5 million" are now not understood, rather than understood correctly. Reading them would mean
  changing how the amount is converted, in lines another open PR changes; leaving them unread is honest and
  the preview shows that no budget was taken.
- The comma is removed from the text `understand` reads, so the preview's "words" show "budget of $1500"
  rather than "budget of $1,500". The task text the agents get is unchanged.
- Commas are treated as thousands separators only in groups of exactly three digits after a "$" or before
  "usd"/"dollars". A European "1.500" (dot as separator) is not read either way.

## Not changed

The preview's "Up to $1500.00" has no thousands separator; that's formatting, left as it is.
