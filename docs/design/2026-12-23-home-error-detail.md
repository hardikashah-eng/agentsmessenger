# Home page: show the server's reason when a request fails

## Problem

The owner's home page (`home.html`) builds every error message in `api()` as
`new Error(out.detail || out.message || r.statusText)`. That works for a string `detail` (an
`HTTPException`) and for the messenger's own `{"error", "message"}` bodies, but not for the two other
shapes the server sends:

- **Request validation errors.** The server has no handler for `RequestValidationError`, so FastAPI
  answers 422 with `detail` as a list of field errors. `new Error([...])` turns the list into
  `"[object Object]"`. The owner sees that text when, for example, they type `7:00` as a quiet-hours
  time (the field needs `07:00`) or a negative daily cost cap in Settings.
- **A `null` body.** `r.json()` resolves to `null` for a body of `null`, and `out.detail` then throws a
  `TypeError`, so the message reads "Cannot read properties of null" and `e.status` is lost (a 401
  no longer reloads the page into the sign-in screen).

Over HTTP/2 `r.statusText` is empty, so a failure with no body showed an empty message.

## Change

`api()` calls a new `errorText(body, fallback)`, the same helper the advanced view gets in #139:

- `message` first (the messenger's own errors), then `detail`;
- a list `detail` becomes `field: msg` per error, joined with `; `;
- an object `detail` is shown as JSON; a `null` or empty body falls back to the status text, then to
  "Request failed".

`e.status` is always set, so the callers that branch on it (401 → reload, 422 → "send as one task")
keep working.

## Tests

`tests/test_home_error_detail.py` runs the page's real `api()` and `errorText()` in Node (skipped when
`node` is missing) against each body shape, and against the field errors pydantic really produces for
`NotifyPrefs` (`quiet_start: "7:00"`) and `MessengerCapIn` (`daily_usd: -5`), with `loc` prefixed by
`body` as FastAPI does.

## Trade-offs

- The field name is the last `loc` part (`quiet_start`), not a friendly label; it is enough to point the
  owner at the right box, and keeps the helper generic.
- `errorText` is copied from #139 rather than shared, because each page is one self-contained HTML file
  with no shared script.
