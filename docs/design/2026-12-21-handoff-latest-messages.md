# Handoff packets read the latest messages

Date: 2026-12-21
Status: proposed

## Problem

`HandoffMixin.handoff_packet` built every packet from `store.thread_messages(t.id, 0, 500)`.
That call pages forward from the start of the thread (`seq > after ORDER BY seq LIMIT n`), so it
returns the first 500 messages. In a thread longer than that, `so_far`, `answers`, `artifacts` and
`memory_refs` came from the oldest part of the thread. An agent taking over long-running work was
told where the work stood hundreds of messages ago, and missed the owner's latest answers.

## Change

- The packet reads `store.last_messages(t.id, RECENT_MESSAGES)` (500, oldest first), which already
  exists and pages backwards with `ORDER BY seq DESC LIMIT n`.
- The original ask no longer has to be inside that window. The packet uses the router's own
  `_original_request` (by `routing.request_seq`, else the first request in the thread), and treats
  "no request" as an empty goal, as before.

The read stays bounded at 500 messages, plus at most one lookup for the request.

## Trade-offs and assumptions

- `artifacts` and `memory_refs` now come from the latest 500 messages, so very old artifacts drop
  out of a long thread's packet. The packet already caps them at 20 and the full thread stays
  readable, so recent ones are the better pick.
- An `ask_human` whose question sits just before the window loses its question; its answer is not
  shown alone. A question at the window's end with no answer yet still shows with `answer: null`.
- Without `request_seq`, the fallback now scans the first 50 messages (the router's rule) instead of
  the first 500. A thread's request is its first message in practice, and the router sets
  `request_seq` on first assignment.

## Follow-ups

- `HomeView._last` (`home.py`) has the same forward-paging read for "latest message of an intent".
- Several readers (`costs.py`, `market.py`, `notify.py`, `planner.py`, `a2a.py`, `bus.context_pack`)
  read `thread_messages(t.id, 0, 10_000)`; past 10,000 messages they see only the start of a thread.
