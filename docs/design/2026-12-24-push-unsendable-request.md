# A push notification that can't be sent no longer stops everyone else's

Date: 2026-12-24 · Scope: `src/agentsmessenger/a2a_inbound.py`, `docs/a2a-streaming.md`

## Problem

An outside A2A client can register a push webhook with a `token` or
`authentication.credentials` that holds a non-ASCII character (`"jeton-été"`),
or a URL with a control character (`\x00`, `\x7f`). Both pass `parse_push`.
At delivery, httpx can't build the request: header values must encode as ASCII
(`UnicodeEncodeError`), and a URL with control characters raises
`httpx.InvalidURL`, which is not an `httpx.HTTPError`. Neither is an
`OSError`, so the error leaves `_attempt`, then `deliver_due`, then the
background `_run` task:

- the push worker dies (`Task exception was never retrieved`), so no webhook on
  the server gets another notification until someone sets a new config;
- the bad notification stays at the head of its queue, so the restarted worker
  dies on it again, and every webhook after it in the list is never served.

One client's odd token stops push notifications for every other client.

## Change

1. Refuse at set time, with JSON-RPC `-32602`: a `token` or `credentials` that
   isn't printable ASCII (`str.isascii() and str.isprintable()`; tabs and line
   breaks are refused too), and a webhook URL with a C0 control character or
   DEL (`check_webhook`, so delivery-time re-checks see it as well). Non-ASCII
   letters in a URL are still allowed: httpx percent-encodes them and IDNA-encodes
   host names.
2. Defence in depth: `HttpxPoster` turns `httpx.InvalidURL` into `ValueError`,
   and `_attempt` treats a `ValueError` from the transport as `gave_up`. A
   request that can't be built fails the same way on every retry, so it is
   dropped (counted in `stats["gave_up"]`) and the loop moves on to the next
   notification and webhook.

## Trade-offs

- A client that really sent a non-ASCII token now gets an error instead of a
  config that never delivered. A header value can't carry it, so nothing that
  used to work stops working.
- Treating every `ValueError` from a custom `Post` as permanent could drop a
  notification a retry would have delivered, if some transport used
  `ValueError` for transient faults. httpx does not; the contract stays "raise
  `OSError` to retry".
- Configs are kept in memory, so no stored config needs migrating.

## Tests

`tests/test_a2a_push_unsendable.py`: give-up and keep going on both error kinds,
the background worker surviving, refusals for non-ASCII and line-break secrets
and control-character URLs, printable ASCII and non-ASCII URL text still
accepted, and `HttpxPoster` mapping `InvalidURL` to `ValueError`. All fail on
main except the two "still accepted" checks.
