# two_agents example: ask the summarizer this run started

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix (examples)

## Problem

`examples/two_agents.py` registers a "planner" and a "summarizer" with the observer token. Names are
unique, so on a second run against the same messenger both names are taken and the script registers
`planner-<time>` and `summarizer-<time>` instead. The first run's "summarizer" stays in the directory,
still offering `text.summarize`, though no process listens for it any more.

The planner then asked for the capability (`planner.request("text.summarize", ...)`), so the router chose
among every agent that offers it. The old "summarizer" has a finished job behind it, and if the owner
approved that job in the viewer (as the docstring invites) it ranks higher. The router assigned the
thread to it, and only an assigned agent may claim. The new summarizer's claim was refused, no result
came, and after ten seconds the script crashed:

```
IndexError: list index out of range      # print("Result:", ctx["latest_results"][-1]["payload"])
```

The context summary printed just before says so: "Router assigned it to summarizer".

A second, smaller fault: the script waited for the thread to be `done`. A result is checked first, by a
reviewer agent or, with none running, by the owner in the viewer, so the thread stays `verifying` and
every run sat out the whole ten seconds before printing a result it already had.

## Fix

- Address the request to the summarizer this run registered (`send("request", to_agent=<its id>)`).
  A message can name an agent or a capability, not both, so the thread no longer records the capability.
  The script still lists the directory for `text.summarize`, so the example still shows discovery.
- `wait_for_result()` polls the context pack until a result is posted or the thread ends (`done` or
  `failed`), up to `RESULT_TIMEOUT_S` (10 s).
- With no result, print where the thread stands and exit 1 instead of crashing. `main()` returns 0 on
  success, and the script exits with it.
- Stop the summarizer's listener as soon as the wait ends, also when no result came.

## Tests

`tests/test_two_agents_example.py` loads the example by path and replaces its `Client` with a small
stand-in that calls an in-process `Bus` (the real router, guards and store, with no HTTP server). It
runs the example twice with the owner's approval in between, checks the quick return while the
review is pending, the no-result path and a failed thread. All four fail on main: the second run hits the
IndexError above, the first run returns only after the full ten seconds, and `wait_for_result` doesn't exist.

## Trade-offs and assumptions

- Direct addressing skips the router for this one request, so the example no longer shows the router
  choosing a worker. `examples/demo.py` with `examples/agents/run_all.py` still does, and those agents keep
  their names (and tokens) across runs through `Agent.connect`, so they don't have this problem.
- The first run's agents stay registered. Removing them needs an API the example doesn't have, and
  reusing them would mean saving their tokens, as `Agent.connect` does; that is a bigger change than this fix.
- The test stand-in mirrors only the SDK calls the example makes. A change to how the server maps those
  calls onto the bus wouldn't show up here; the server's own tests cover that.
