# Refuse an app registration whose body isn't a JSON object

Status: proposed (draft PR) · Date: 2026-12-24 · Type: bug fix

## Problem

`POST /oauth/register` (dynamic client registration, RFC 7591) parsed the body with `request.json()` and
went straight to `meta.get("redirect_uris")`. It only caught bodies that weren't JSON at all. A body that is
valid JSON but not an object (an array such as `[{"redirect_uris": [...]}]`, `null`, a string, a number or
`true`) raised `AttributeError` inside the handler, so the app got a bare `500 Internal Server Error` with no
`error` field and no `Cache-Control: no-store`, and the server logged a traceback for what is a client mistake.

RFC 7591 section 3.2.2 says a registration the server won't accept gets `400` with `invalid_client_metadata`
(or `invalid_redirect_uri`). An app developer debugging a connector, or a client library that wraps the
metadata in an array, saw a server crash instead of being told what to fix.

Reproduced on main by calling the mounted handler with a starlette `Request` for each body: all five raised
`AttributeError`; a non-JSON body and a normal object behaved as expected (400 and 201).

## Fix

After the JSON parse, `register` checks `isinstance(meta, dict)` and otherwise answers
`400 {"error": "invalid_client_metadata", "error_description": "body must be a JSON object"}` with the usual
`no-store` headers. Bodies that are objects go through exactly as before.

## Tests

`tests/test_oauth_register_body.py` posts each non-object body and expects 400 `invalid_client_metadata`
with `no-store`; it also pins that a non-JSON body keeps its old answer and that a normal registration still
returns 201. The tests use FastAPI's `TestClient` and run in CI.

## Trade-offs and assumptions

- Only the body's top-level shape is checked. Field types inside the object (for example a non-string
  `client_name`, which is stored as its `str()`) are left as they are; tightening those changes what existing
  registrations accept and belongs in its own change.
- The description names the expected shape rather than echoing the body back, so nothing the caller sent is
  reflected in the reply.
