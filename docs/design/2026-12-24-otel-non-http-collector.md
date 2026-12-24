# OpenTelemetry export treats a collector that doesn't answer with HTTP as an export failure

Date: 2026-12-24. Status: implemented.

## Problem

`otel.post_json` promises to raise `ExportError` on any failure, and the exporter relies on that: `tick` backs off and
`_send` records `last_error` only for `ExportError`, and the backfill route maps it to `502`. `post_json` caught
`HTTPError`, `URLError`, `OSError` and `ValueError`. `urllib.request.urlopen` wraps socket errors in `URLError` while it
sends the request, but it lets `http.client`'s own errors through unwrapped, and those aren't `OSError`:

- `BadStatusLine`: something other than an HTTP server is listening on the endpoint's port (an SSH daemon, a gRPC-only
  collector port, a TLS port reached over `http://`).
- `HTTPException("got more than 100 headers")` and `LineTooLong`: malformed headers.
- `InvalidURL`: a URL that `urlsplit` accepts but `http.client` rejects, such as a non-numeric port.

Reproduced on main against a local socket that answers with those bytes:

- `tick()` raised instead of returning `{"exported": 0, "error": ...}`. `failures`, `retry_at` and `last_error` stayed
  unset, so `GET /v1/observe/otel` showed no error, and the server's ticker (`safe_tick`) logged a traceback and posted
  to the endpoint again on every tick with no backoff.
- `POST /v1/observe/otel/export` failed with a server error (500) instead of `502` with the reason.

## Decision

`post_json` catches two more exceptions after the existing clauses:

- `InvalidURL` becomes `ExportError("the OTLP endpoint is not a valid URL (check its host and port)")`. Its message
  can quote the host, so it isn't passed on.
- Any other `HTTPException` becomes `ExportError("the OTLP endpoint did not answer with valid HTTP (<class name>)")`.
  Only the class name is kept: a `BadStatusLine` message is the raw first line the other server sent, which would then
  show in the status endpoint and the logs.

`RemoteDisconnected` is both an `HTTPException` and an `OSError`; it was caught as "could not reach" before and still is.

## Trade-offs

- The fix is in `post_json`, the default transport, not in `_send`. A custom `PostFn` keeps the documented contract of
  raising `ExportError`; one that lets other exceptions out still escapes `tick`, which `safe_tick` already contains.
- The not-HTTP message drops the server's own text. Diagnosing which program answers needs a look at the port itself.

## Not changed

- Endpoint validation at start-up (an open change checks host and port when the config is read).
- `SlackAPI._https` also calls `urlopen` without catching `HTTPException`; that is a separate follow-up.
