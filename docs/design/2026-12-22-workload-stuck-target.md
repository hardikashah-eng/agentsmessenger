# Workload suggestions: never move work to an agent that is itself stuck

Date: 2026-12-22 · Status: draft PR · Builds on [Who's doing what](2026-12-13-workload.md)

## Problem

"Who's doing what" suggests moving a waiting task off a Stuck or Overloaded agent to an agent that "has room" (the 2026-12-13 design). The candidate check only looked at open-task count (fewer than `BUSY_AT + 1`), whether the agent is online and unpaused, and whether it already tried the task. It never looked at the candidate's own status.

So an online agent with one task it hasn't picked up in time, which the same view labels **Stuck**, passed the check. With two such coders, the view told the owner to move a's task to b with the reason "b-coder is free", while listing b-coder as Stuck a few lines above. Pressing Move hands more work to an agent whose own work isn't moving.

The reason text also said "is free" for every target, including one that already had an open task (or had just been handed one by an earlier suggestion in the same list), while the design and the existing test ("helper takes at most two") define the rule as "has room", not "free".

## Change

- `workload.py`: a candidate whose status is Stuck or Overloaded (`NEEDS_HELP`) is skipped. The room rule (`load < BUSY_AT + 1`) is unchanged, matching the design and `test_overloaded_agent_and_questions_for_you`.
- The reason says "is free" only when the target has no open tasks at that point in the list, and "has room (N open task[s])" otherwise.

## Testing

`tests/test_workload_targets.py` (bus level, no HTTP): two online coders each stuck on one task get no suggestions; with a third idle coder both tasks go to it, the first reason saying "is free" and the second "has room (1 open task)". Both fail on main.

## Trade-offs

- A stuck agent with a single late task may simply be slow to poll; skipping it means fewer suggestions in that case. Moving work onto it is worse, since the owner can't tell from the card.
- The reason text changes for second and later suggestions to the same agent; anything matching "is free" for those would need updating (nothing in the repo does).
