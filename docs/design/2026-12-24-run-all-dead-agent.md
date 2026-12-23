# run_all.py: a dead agent stops the process with status 1

Status: proposed (draft PR) · Date: 2026-12-24

## Problem

`examples/agents/run_all.py` runs the five reference agents on daemon threads and then joins
them one by one. When one agent's `run()` ends on its own (for example `Client.events()` raises
because the server restarted mid-stream), Python prints that thread's traceback once and the
process carries on with four agents. Nothing reports it again, the main thread keeps waiting on
the first agent, and Ctrl-C later exits with status 0. If every agent fails at start-up, the
joins return and the process exits 0 too. A supervisor (systemd, Docker, a shell loop) sees a
healthy process, so the dead agent is never restarted and work routed to it waits for the claim
timeout.

## Change

`run_all.py` now has `supervise(agents, poll_s=1.0, out=sys.stderr)`:

- starts one daemon thread per agent, named after the agent (tracebacks say `Exception in thread coder`);
- checks every `poll_s` seconds whether any thread has ended;
- if one has, prints `[run_all] coder stopped unexpectedly ...` to stderr, calls `stop()` on every
  agent and returns 1; `main()` exits with that status;
- on Ctrl-C, calls `stop()` on every agent and returns 0, as before.

## Decisions

- **Fail fast, not limp on.** One dead agent stops the whole set, so a supervisor restarts all
  five. The alternative (keep the others running and only log) keeps the process looking
  healthy, which is the bug. Cost: a flaky agent bounces the healthy ones.
- **No join after `stop()`.** Measured on main with real `Agent` objects on fake clients: a task
  already running in an agent's `ThreadPoolExecutor` finishes after Ctrl-C, because the
  executor's worker threads are not daemon threads and the interpreter joins them at exit. A
  bounded join would only let `Agent.run`'s `finally` run `shutdown(cancel_futures=True)`, which
  drops queued work, and it would hold Ctrl-C for up to the 20 s SSE reconnect. So the lead
  "in-flight work is killed on Ctrl-C" did not reproduce, and that part is not changed.
- **No restart inside the process.** Restarting is the supervisor's job; a restart loop here
  would need back-off and would hide repeated failures.

## Tests

`tests/test_run_all.py` (four fail on main):

- run_all as `__main__` with fake agent modules in a child process: one agent raises, the process
  exits by itself with status 1 and names the agent; every agent failing at start exits 1;
  Ctrl-C exits 0 and stops every agent (passes on main too, guards the old behaviour);
- `supervise()` in-process: stops the others and returns 1 when one returns; returns 0 on Ctrl-C.

## Limits

- Detection takes up to `poll_s` (1 s).
- A second Ctrl-C while a long handler is still running still kills it mid-task; that is the
  user forcing an exit.
- An agent that hangs (alive but stuck) is not detected; that needs heartbeats from `Agent`.
