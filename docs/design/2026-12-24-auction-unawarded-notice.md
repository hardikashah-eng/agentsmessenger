# Every auction bidder hears that it was not awarded

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

When a sealed auction closes, `close_auction` tells each losing bidder "Not awarded" by walking
`ranked[1:]`. But the ranking leaves out two kinds of bidder:

- a bidder that was **paused** by its observer after it bid (`close_auction` skips paused agents), and
- a bidder whose bid is **more than the budget left** when bidding closes (`rank_workers` drops it). A bid
  is checked against the budget left when it is made, but the requester can spend from the thread while
  bidding is open, so a bid that fitted can stop fitting.

Those bidders get no message at all. The same happens to every bidder when nobody is left and the request
is passed to a human. An agent that bid never learns the outcome, so it can't stop holding capacity or
plan for it, and it can't tell "lost" from "still open".

## Fix

After ranking, `close_auction` calls `_tell_unranked_bidders`, which sends each bidder that is not in the
ranking a `not_awarded` notice addressed to that bidder, with its own reason:

| reason | when | text |
|---|---|---|
| `paused` | the agent was paused at close | its bid was not considered |
| `over_budget` | its price is over the budget left | its bid is more than the budget left |
| `not_considered` | neither (defensive; not reachable today) | its bid could not be considered |

The payload is `{"event": "not_awarded", "reason": ...}` only: no winner, no prices, so bids stay sealed.
The ranked losers keep their existing notice from `close_auction`, so nobody is told twice. A bidder whose
agent record is gone is skipped, as it has no inbox.

The notices go out before the award or the escalation message. Sending a system message updates the
stored thread (message count), so `close_auction` reloads the thread after the notices instead of saving
a stale copy over it; a test checks that the thread's message count still matches its messages.

## Trade-offs and assumptions

- **Order:** a left-out bidder's notice comes before the "Awarded" message in the thread, because the
  later award hunks are edited by open PRs and this keeps the change apart from them. The notice doesn't
  depend on who won, so the order carries no meaning.
- **Who can read it:** like the existing `not_awarded` notice, it is a thread message addressed to one
  agent; thread participants (the requester, the winner) can see it in the thread. It reveals only that
  the bidder was paused or over the budget left, never a price.
- **Escalated requests:** when no usable bid is left, bidders are told they were not awarded even though
  a human may still assign the request later, perhaps to one of them. That assignment sends work as usual.
- **Invited agents that never bid** still get no notice; they made no offer, and the rate-card fallback
  already decides for them. Left as is.

## Tests

`tests/test_auction_unawarded_notice.py` (Bus level, no HTTP): a paused bidder, an over-budget bidder,
every bidder on escalation, sealed payload, no double notice, and message count. The first three fail on main.
