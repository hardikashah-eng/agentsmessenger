# OTLP endpoint: keep IPv6 brackets, turn export off for a malformed URL

## Problem

`OtelConfig.public_endpoint()` is what `GET /v1/observe/otel` shows as `endpoint`. It rebuilt the URL from
`urlsplit(...).hostname` and `.port`, which has two faults:

- `hostname` drops the brackets around an IPv6 literal, so `http://[::1]:4318/v1/traces` was shown as
  `http://::1:4318/v1/traces`, which is not a valid URL. Anyone copying it into a collector or a client got a
  parse error, and the display hid what was really configured.
- `.port` raises `ValueError` for a non-numeric or out-of-range port (`http://collector:43x8/...`,
  `:99999`). `from_env` only checked the scheme, so such an endpoint was accepted as enabled, every tick
  failed to post, and `GET /v1/observe/otel`, the place an operator would look to see why, answered 500.

Worse, `from_env` itself called `urlsplit` unguarded. An endpoint with an unbalanced bracket
(`http://[::1/v1/traces`) raised `ValueError` inside `mount_otel`, so `create_app` failed and the whole
server would not start over an optional tracing setting.

## Change

- `_endpoint_problem(endpoint)` checks the scheme, that the URL parses, that the port is valid and that
  there is a host. It never raises. `from_env` sets `disabled_reason` from it, the same way it already did
  for a wrong scheme or protocol, so the status endpoint says what is wrong and nothing is posted.
- The reason for an unparsable URL is a fixed sentence: Python's message can quote the netloc, and the
  netloc can hold `user:password@`, so it is not passed on to the status or the 409 message.
- `public_endpoint()` keeps host and port as written (`netloc` after the last `@`), so IPv6 brackets and
  zone IDs survive and credentials, query and fragment are still dropped. It returns `None` instead of
  raising when the URL can't be parsed (only possible for a config built by hand).

## Trade-offs

- An endpoint with a bad port used to count as "enabled" and fail on every tick; it now counts as off,
  with a reason. That is a visible change in `enabled`, chosen because the endpoint could never work.
- Host case is no longer lowercased in the shown endpoint; it is shown as the operator wrote it.
- Port `0` is now shown (`:0`) where it was dropped before; it is still accepted, as before.
