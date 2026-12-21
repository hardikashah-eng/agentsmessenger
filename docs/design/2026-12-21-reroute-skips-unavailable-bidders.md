# After an auction, reroute only to a bidder that can still take the work

Status: proposed (draft PR) · Date: 2026-12-21 · Kind: bug fix

## Problem

When an auction closes, the ranked bids are stored on the thread as `routing.candidates`. If the winner
later fails the work, hits a cost cap, or doesn't pick it up in time, `reroute` gives the work to the
next-best bid in that list. It only skipped bidders that had already tried.

A bidder can become unable to take the work between the auction and the reroute:

- the owner **paused** it, or
- it **spent** since it bid, so its bid is now more than it has left under a cost cap.

`reroute` still assigned the work to such a bidder and sent it a work copy. A paused agent's claim is
refused (423) and a capped agent's claim is refused (402), so the work sat assigned to an agent that
could not claim it until the pickup timeout moved it on, or, if every runner-up was in that state, the
thread stayed open instead of failing or going to a human. Fresh routing (`_offers`) already leaves out
paused and capped agents; only the auction runner-up path skipped those checks.

## Change

`reroute`'s "awarded" branch now keeps a candidate only if `_bidder_can_take` says so: the agent still
exists, is not paused, and `can_take_work(agent, its bid price)` holds. Everything after that is unchanged:
with someone left, the first of them gets the work; with nobody left, a failure fails the thread and a
timeout or release escalates to a human, as before.

## Tests

`tests/test_reroute_awarded.py` (bus level, no HTTP): three bidders, the winner fails, and

- a paused runner-up is skipped for the third bidder;
- a runner-up whose bid is over what its cap leaves is skipped;
- with every runner-up paused, the thread fails as it does when nobody is left;
- a runner-up that can take it still gets it (unchanged behaviour).

The first three fail on `main`.

## Trade-offs and assumptions

- The runner-up list stays the auction's: a skipped bidder isn't replaced by an agent that never bid.
  When no bidder is left, the existing "nobody left" path runs. Falling back to standing rate cards
  there is a possible follow-up, but it would change who can win sealed work, so it is left out here.
- A skipped bidder is not added to `routing.tried`, so if it is unpaused (or its cap resets) before a
  later reroute, it can still be next in line.
- The check uses the bid price, the price the thread would record for that bidder.
- A bidder whose card dropped the capability since bidding is not checked here; claims by assigned
  agents are allowed regardless, so this matches existing behaviour.
