# Advanced view: show the server's reason when a request fails

Status: proposed (draft PR) · Date: 2026-12-23

## Problem

The advanced view (`/console`, `viewer.html`) builds every error it shows from the response's `message` field,
falling back to the HTTP status text:

```js
throw new Error((await r.json().catch(() => ({}))).message || r.statusText);
```

Only the messenger's own errors (`GuardError`, `NotFound`, `Forbidden`) carry `message`. Errors raised with
FastAPI's `HTTPException`, and request-validation errors, carry `detail` instead: a string, or a list of field
errors. The view dropped those and showed only "Unprocessable Entity", "Not Found" or "Conflict". For example,
the Add agent form, picking "A2A agent" with no remote URL, answered `422 {"detail": "remote_url is required
for an A2A agent"}`, and the owner saw "Unprocessable Entity" with no hint of what to fix. The home page
(`home.html`) already reads `detail` first; the advanced view did not.

## Change

A small `errorText(body, fallback)` helper in `viewer.html`, used by `api()`:

- `message` first (the messenger's own errors, unchanged);
- then `detail`: a string as is; a list of field errors as `field: msg` joined with `; `; any other object as JSON;
- then the status text, as before (also for empty or non-JSON bodies).

## Trade-offs

- **`message` before `detail`.** Keeps every message the view showed before. No endpoint sends both today.
- **Field errors shortened to the last `loc` part** (`kind: Field required`), which reads better in an alert
  than the full `body.kind` path. A nested field shows only its leaf name.
- **No shared JS module.** `home.html` and `viewer.html` each keep their own small `api()`; merging them is a
  larger change and out of scope.

## Tests

`tests/test_viewer_error_detail.py` extracts the real `api()` and `errorText()` functions from `viewer.html`
and runs them in Node with a stubbed `fetch`: string, list and object `detail`, `message`, empty and null
bodies. A second test feeds it the actual 422 bodies the onboard endpoint returns (through `TestClient`). Both
are skipped where Node isn't installed (GitHub's Ubuntu runners ship it).
