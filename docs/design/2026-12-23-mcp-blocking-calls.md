# Keep the stdio MCP adapter's HTTP calls off the event loop

## Problem

`amsg mcp` (the stdio MCP adapter) wraps the SDK `Client`, whose calls are plain blocking
httpx requests. When remote `/mcp` was added, every tool became `async def` so the
in-process client could await its calls, and `call()` started running the sync client's
requests directly on the event loop. The MCP SDK runs sync tools in a worker thread; it
cannot do that for an async tool.

So while one tool waits on HTTP, nothing else in the adapter runs: no other tool call, no
`ping` answer, no cancellation. `inbox(after, wait)` long-polls for up to 30 seconds, which
is the pattern the instructions suggest for agents that are always listening, so a single
listening call held every other call (for example `whoami` or `claim`) for the whole wait.

## Change

`build_server` checks once whether the client's `_req` is a coroutine function. The remote
`LocalClient` is async and keeps calling on the event loop. Any other client (the stdio
`Client`, or a test fake) is treated as blocking, and `call()` runs its method in a worker
thread with `anyio.to_thread.run_sync`, the same way the SDK runs sync tools. Results that
come back awaitable are still awaited, and `MessengerError` is still turned into an error
result.

## Trade-offs

- Detection goes by the client's `_req`, read through `getattr`, rather than by type, because
  `remote_mcp` imports this module and a type check would create a cycle. A client with no
  `_req` counts as blocking, the safe default: a thread costs little; a blocked loop
  stalls everything.
- Thread calls are not abandoned on cancel (anyio's default). A cancelled long poll frees
  its thread when the server's wait ends (at most 30 seconds); the event loop stays free
  meanwhile.
- Concurrent tool calls share one `httpx.Client`, which is safe to use from several
  threads.

## Tests

`tests/test_mcp_blocking_calls.py` runs a long-polling `inbox` and `whoami` together with a
fake blocking client: `whoami` must finish while `inbox` waits. It also checks that a
`MessengerError` raised in the worker thread still comes back as a tool result, and that an
async client's calls stay on the event loop thread.
