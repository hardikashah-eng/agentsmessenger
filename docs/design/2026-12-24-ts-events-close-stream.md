# Close the SSE connection when a TypeScript caller stops reading events

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`Client.events()` in the TypeScript SDK pipes the response body through a `TextDecoderStream` and reads
the decoded stream. When the caller stopped early (`break` or `return` in `for await`, or a throw in the
loop body), the generator's `finally` released the reader's lock and called `r.body.cancel()`. But
`pipeThrough` locks `r.body` to the pipe, so that `cancel()` always rejected, and the rejection was
swallowed. Nothing cancelled the pipe, so the HTTP connection stayed open.

What the user sees:

- With the default `timeout: 0` (stream stays open), a Node script that reads one delivery and breaks never
  exits: the open socket keeps the event loop alive. Reproduced against a local HTTP server: the script
  printed "loop done" and was still running when `timeout 6` killed it.
- The server keeps a stream open for a client that is no longer reading.

`Agent.run()` was not affected in its normal path, because `stop()` aborts the request's signal; direct
`Client.events()` callers have no such signal unless they pass one.

## Fix

Cancel through the reader in `finally`: `await reader.cancel().catch(() => undefined)`. Cancelling the
readable end of the pipe cancels the source body, which aborts the fetch and closes the connection. On a
stream that already ended, the cancel is a no-op.

## Tests

`sdk/typescript/test/events-close.test.ts` serves a stream that sends one delivery and stays open, and checks
that its source is cancelled after a `break` and after a throw in the loop body. Both fail on main. The file
is imported from `client.test.ts` so `npm test` runs it without editing `package.json`'s file list, which an
open PR also changes.

## Trade-offs

- The import from `client.test.ts` is a workaround for a merge conflict; once that PR lands, the file can be
  listed in `package.json` and the import dropped.
- Errors from `cancel()` are still swallowed: the caller already stopped, and a failed cancel has nothing
  useful to report.
