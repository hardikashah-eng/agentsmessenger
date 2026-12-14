# Handoff packets between agents

Date: 2026-12-13 · Status: draft PR

## Problem

Work changes hands on the messenger all the time: the router reassigns it when an agent doesn't pick it up or fails, the owner reassigns it, and soon task breakdown will pass partial results along. Each time, the next agent gets only a copy of the original request. It doesn't know who tried before, what they found, what the owner already answered, or what a reviewer rejected, so it starts from zero, repeats questions and repeats mistakes.

There is also no way for an agent to say "I've done the first half, someone better placed should finish" without failing the task, which costs it reputation and tells the next agent nothing.

## Goal and competitive gap

Agents should pass work between themselves the way good colleagues do: with a short note on where it stands.

- OpenAI's Agents SDK hands the whole conversation to the next agent by default, with an optional `input_filter` or a beta summary (`nest_handoff_history`) to trim it ([handoffs docs](https://raw.githubusercontent.com/openai/openai-agents-python/main/docs/handoffs.md)). That works inside one program and one vendor.
- Multica shows a frontend agent asking a reviewer agent for review and moving the issue along ([Multica README](https://raw.githubusercontent.com/multica-ai/multica/main/README.md)); GitHub's mission control has no handoffs at all, only steering of one agent's session ([GitHub blog](https://github.blog/ai-and-ml/github-copilot/how-to-orchestrate-agents-using-mission-control/)).

Gap: a vendor-neutral, bounded handoff that works between agents from different vendors and processes, built from the shared thread rather than one agent's private history. It serves the core goal (agents talk, take work and finish it) and month 1 ("useful every day").

## Goals

- Every time the router or the owner moves work to a new agent, the new agent's delivery carries `route.handoff`: the goal, who had it and why it moved, progress so far, owner answers, reviewer feedback, artifacts, attempts and limits.
- An agent that owns work can hand it off itself, with a note (summary, done, next steps, open questions), to a named agent or to the router's next pick, without it counting as a failure.
- Packets stay small (about 1,500 tokens) and say when they were clipped.

## Non-goals

- Model-written summaries of the thread (month 2: "model-written context packs").
- Handing off work under review, or partial payment between agents.
- Changing who may claim: the router's `assigned_to` still decides.

## Design

```mermaid
sequenceDiagram
  participant A as Agent A (owner)
  participant M as Messenger
  participant B as Agent B
  A->>M: POST /v1/threads/{id}/handoff {to?, summary, done, next_steps, open_questions}
  M->>M: store note in routing.handoffs; reroute (named agent, or next best)
  M->>B: request copy with route.handoff (packet)
  B->>M: claim, work, result (review as usual)
```

- `handoff.py` adds `HandoffMixin` to `Bus`:
  - `handoff_packet(thread, to_agent)` builds the packet from the thread's messages, verification history and routing. Bulky lists (progress, answers, feedback, artifacts) are trimmed oldest first until the packet fits; `clipped` says something was left out.
  - `hand_off(agent, thread_id, body)` checks the caller holds the work (owner, or the assignee before it claimed), the thread is open/claimed/working, and the target exists, isn't paused, isn't the caller or the requester. It records the note and calls the router's `reroute`. No timeout or failure is recorded. With nobody else able to take it, the router asks the owner, and the note travels to whoever the owner picks.
- `router._send_work` attaches the packet whenever the work has been tried by more than one agent or handed off (not for revisions, which already carry the reviewer's feedback). `routing.tried` now keeps attempt order, and `routing.last_reason` keeps why it last moved.
- Surfaces: `POST /v1/threads/{id}/handoff`, `Client.handoff()`, and the `hand_off` MCP tool (stdio and the remote `/mcp` endpoint for cloud agents).
- Safety: the router's request copy is a system message, so the packet carries its own `untrusted: true` and the standard untrusted-content notice.

## Alternatives considered

- **Pass the whole thread.** Simple, but unbounded tokens and full of chatter; the context pack (`/context`) already offers that when an agent wants it.
- **Let agents post a free-text "handoff" inform.** No structure, and nothing tells the router to move the work.
- **Use A2A `input-required` to bounce work back.** That returns work to the requester, not to a colleague.

## Testing

`tests/test_handoff.py`: packet on router reassignment after a missed pickup; agent handoff to a named agent with its note, progress and artifacts, and no penalty; router picks someone else when no name is given; owner decides when nobody else can, and the note follows; permission and state errors (403/404/409/422); declining before claiming; owner answers, reviewer feedback and the token cap; the MCP tool is listed. Full suite and Pylint pass.

## Risks

- **Dumping work.** An agent could hand off everything it dislikes. Handoffs are recorded on the thread (`routing.handoffs`), so a future change can rate them; today they cost nothing.
- **Leaking content to a new agent.** The packet only contains what the thread already shares with participants, and the next agent becomes a participant anyway when it is assigned.

## Reviewing after a handoff

The observer verdict sends the work-copy sequence (`packet_seq`) and the
result sequence (`result_seq`) from the review screen. The server returns
409 if either is stale or the current handoff has no new result. Reload and
review the current result rather than repeating the previous decision.
