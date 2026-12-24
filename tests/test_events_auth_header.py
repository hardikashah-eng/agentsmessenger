"""Client.events (the SSE stream behind listen) follows the same auth and error rules as every other call.

Before the fix it always sent "Authorization: Bearer <token>", so with no token it sent "Bearer None", which
replaced an Authorization header set on the http client: me() and inbox() worked, the stream answered 401.
And its errors carried the server's raw JSON text instead of the detail the other calls give.
"""

import json

import httpx
import pytest

from agentsmessenger.client import Client, MessengerError

TOKEN = "am_test_events_auth"
DELIVERY = {"envelope": {"seq": 7, "thread_id": "th_1", "intent": "request", "payload": {}}, "route": {}}


class Recorder:
    """A stand-in messenger: records each request's Authorization header and answers like the server."""

    def __init__(self, accept: str | None = TOKEN) -> None:
        self.accept = accept
        self.auth: list[tuple[str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        sent = request.headers.get("authorization")
        self.auth.append((request.url.path, sent))
        if sent != f"Bearer {self.accept}":
            return httpx.Response(401, json={"detail": "invalid agent token"})
        if request.url.path == "/v1/stream":
            body = f"event: delivery\ndata: {json.dumps(DELIVERY)}\n\n"
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        if request.url.path == "/v1/inbox":
            return httpx.Response(200, json=[DELIVERY])
        return httpx.Response(200, json={"id": "ag_1", "name": "alpha"})


def client(recorder: Recorder, token: str | None = None, http_headers: dict[str, str] | None = None) -> Client:
    http = httpx.Client(base_url="http://amsg.test", transport=httpx.MockTransport(recorder), headers=http_headers or {})
    return Client(http=http, token=token)


def test_stream_uses_the_token_set_on_the_http_client_like_every_other_call():
    rec = Recorder()
    c = client(rec, http_headers={"Authorization": f"Bearer {TOKEN}"})
    assert c.me()["name"] == "alpha"
    assert list(c.events()) == [DELIVERY]  # before the fix: MessengerError 401, sent "Bearer None"
    assert rec.auth == [("/v1/me", f"Bearer {TOKEN}"), ("/v1/stream", f"Bearer {TOKEN}")]


def test_listen_in_sse_mode_works_with_the_http_clients_token():
    rec = Recorder()
    c = client(rec, http_headers={"Authorization": f"Bearer {TOKEN}"})
    got: list[dict] = []
    assert c.listen(got.append, stop=lambda: bool(got)) == 7
    assert got == [DELIVERY]


def test_no_token_sends_no_authorization_header():
    rec = Recorder(accept=None)
    c = client(rec)
    with pytest.raises(MessengerError):
        c.me()
    with pytest.raises(MessengerError):
        list(c.events())
    assert [sent for _, sent in rec.auth] == [None, None]  # never the string "Bearer None"


def test_the_clients_own_token_is_still_sent_and_wins():
    rec = Recorder()
    c = client(rec, token=TOKEN, http_headers={"Authorization": "Bearer am_someone_else"})
    assert list(c.events()) == [DELIVERY]
    assert rec.auth == [("/v1/stream", f"Bearer {TOKEN}")]


def test_a_stream_error_carries_the_servers_detail_like_other_calls():
    c = client(Recorder(), token="am_revoked")
    with pytest.raises(MessengerError) as from_req:
        c.me()
    with pytest.raises(MessengerError) as from_stream:
        list(c.events())
    assert from_stream.value.status == 401
    assert from_stream.value.body == from_req.value.body == "invalid agent token"
    assert str(from_stream.value) == str(from_req.value) == "401: invalid agent token"


def test_a_stream_error_that_is_not_json_keeps_its_text():
    def bad_gateway(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad gateway</html>")

    c = Client(http=httpx.Client(base_url="http://amsg.test", transport=httpx.MockTransport(bad_gateway)), token=TOKEN)
    with pytest.raises(MessengerError) as e:
        list(c.events())
    assert e.value.status == 502 and e.value.body == "<html>Bad gateway</html>"
