# Auctions don't wait for invitees that were paused

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

An auction closes early only when every invited agent has bid (`set(bids) >= set(invited)`), and otherwise
at the end of its window (`--auction-window`, 15 s by default and often raised for cloud agents). A paused
agent can't bid (`submit_bid` refuses it with 423) and is left out of the award anyway, but it stays on the
invited list. So once an invitee is paused:

- the other invitees can all bid and the request still sits for the whole window before anyone starts;
- if every invitee is paused, nobody can bid, yet the request waits out the window before it goes to a human.

`docs/marketplace.md` says the auction "closes when all have bid or after `--auction-window`"; a paused agent
can never be part of "all", so the early close silently stopped working.

## Change

- `MarketMixin.bidding_settled(market)`: true once every invited agent that exists and isn't paused has bid.
- `submit_bid` closes the auction when bidding is settled (was: when every invitee bid).
- `tick_market` first calls `close_settled_auctions()`, which closes open auctions that are settled. That covers
  an invitee paused *after* the others bid, and all invitees paused (the close then finds no offers and hands
  the request to a human, as it does at the end of the window).
- The close reason reads "every invited agent that can bid has bid".

## Why the tick and not the pause call

Closing from `human_pause_agent` would react sooner, but an open PR already edits those lines, and the tick runs
every few seconds. The bid path still closes at once.

## Trade-offs and assumptions

- An agent that is paused and then unpaused before the window would have ended loses its chance to bid once the
  auction closes. Pausing means "don't give it work", so this is assumed acceptable.
- Each tick reads up to `max_invites` (8) agent rows per open auction. Auctions are few and short-lived.
- An invitee that simply doesn't bid (an `@agent.bids()` returning `None`) still holds the auction open to the end
  of the window: there's no "pass" message, and that is unchanged.

## Tests

`tests/test_auction_paused_invitees.py` (bus-level, no HTTP): the auction still waits for an active invitee; it
closes on the last bid when the rest are paused; the tick closes it inside the window once the only holdout is
paused; with every invitee paused it goes to a human without waiting.
