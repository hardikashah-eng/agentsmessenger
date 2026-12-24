# The request classifier falls back when the endpoint's reply isn't HTTP or breaks off

Date: 2026-12-24. Status: implemented.

## Problem

`HttpClassifier.classify` turns transport failures into a `ClassifierError`, and the planner falls back to the
rule-based split on any `ClassifierError`. It caught `HTTPError`, `TimeoutError`, `URLError`, `OSError` and
`ValueError`. That misses one family: `urllib.request.urlopen` wraps socket errors in `URLError` while it sends the
request, but it passes `http.client`'s own errors through unwrapped, and those aren't `OSError`:

- `BadStatusLine`: the reply doesn't start with an HTTP status line (a proxy or a misconfigured URL that answers
  with something else).
- `HTTPException("got more than 100 headers")` and `LineTooLong`: malformed headers.
- `IncompleteRead`: a 200 reply whose chunked body breaks off or is corrupt.

Each one escaped `classify` and `Planner.plan`, so `POST /v1/observe/plans` (and its preview) failed with a server
error instead of splitting the request by the rules. The owner's request wasn't created. Reproduced on main against
a local socket that sends those bytes.

## Decision

`classify` catches two more exceptions, before the existing `OSError` clause:

- `IncompleteRead` becomes `bad_response` with the input estimate as its cost, the same as a timeout. The provider
  answered 200 and started the body, so the model ran and the call is probably billed.
- Any other `HTTPException` becomes `unreachable` with no cost, the same as a refused connection.
  `RemoteDisconnected` is both an `HTTPException` and an `OSError`; it was `unreachable` before and still is.

## Trade-offs

- A broken-off body that the provider didn't bill is charged the input estimate. That over-counts a little toward the
  daily cap, which is the safe side; under-counting lets calls run past the cap.
- A reply that isn't HTTP is charged nothing. Nothing shows the request reached a model.
- The fix is in `classify`, not in `urllib_transport`, so a custom transport that raises these errors is covered too.

## Not changed

- `HTTPError` (4xx/5xx) still records nothing.
- `_read` (refusals, null content, oversize bodies) is left to the open change that adds their cost.
- `otel.post_json` and `SlackAPI._https` also call `urlopen` and don't catch `HTTPException`; Slack's also misses a
  `ConnectionResetError` raised while reading the status line. Those are separate follow-ups.
