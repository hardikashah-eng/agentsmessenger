# Handoff packets: verdicts are feedback, and `clipped` covers every list

Date: 2026-12-22 · Status: draft PR

## Problem

`handoff_packet` builds `so_far` from every agent message on the thread whose intent is inform, result, propose or
error. A reviewer answers the router's review request with intent `result` (`Client.review`), so after a rejection the
next agent sees the reviewer's verdict twice: once in `feedback` (from `t.verification`) and once in `so_far`, labelled
`result` as if it were work on the task. It also takes one of the eight `so_far` slots from real progress.

`bus.context_pack` already separates the two: replies to requests the router marked `kind: "verification"` in
`routing.messages` are not counted as results.

Separately, `artifacts` and `memory_refs` are cut to 20 entries, and the token loop may trim them further, but
`clipped` only compared `so_far`, `answers` and `feedback`. A packet could drop shared artifact URIs and still say
nothing was left out, although the module promises that `clipped` says when anything was.

## Change

- `so_far` skips agent messages that reply to a verification request (same rule as `context_pack`). Reviewers' notes
  still reach the next agent through `feedback`.
- `clipped` is true when any of `so_far`, `answers`, `feedback`, `artifacts` or `memory_refs` holds fewer entries than
  it started with, or the packet is still over `PACKET_TOKENS`.

## Testing

`tests/test_handoff_verdicts.py` drives the bus directly: a reviewer rejects, the worker hands off, and the packet's
`so_far` holds only the worker's messages while `feedback` holds the verdict; 25 shared artifacts mark the packet
clipped; exactly 20 do not.

## Trade-offs

- A reviewer's `error` or `inform` reply to a review request is dropped from `so_far` too. It is about the review,
  not the work; the full thread stays readable.
- A verdict sent without `in_reply_to` still counts as progress, exactly as in `context_pack`.
