"""The researcher example fetches only public pages: no loopback, private, link-local or reserved hosts, on any redirect hop."""

import importlib.util
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urljoin

import pytest

from agentsmessenger.agent import Agent

RESEARCHER = Path(__file__).resolve().parent.parent / "examples" / "agents" / "researcher.py"
PUBLIC_IP = "93.184.216.34"
PAGE = "<html><head><title>Hello</title></head><body><p>public page text</p><script>x()</script></body></html>"


class _FakeAgent:
    def handles(self, _capability=None):
        return lambda fn: fn


class _Task:
    def __init__(self):
        self.notes = []

    def progress(self, text, **_payload):
        self.notes.append(text)


class _Response:
    def __init__(self, status_code, text="", location=None):
        self.status_code = status_code
        self.text = text
        self.headers = {"location": location} if location else {}
        self.url = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture(name="researcher")
def _researcher(monkeypatch):
    monkeypatch.setattr(Agent, "connect", classmethod(lambda *_args, **_kwargs: _FakeAgent()))
    spec = importlib.util.spec_from_file_location("researcher_example_under_test", RESEARCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="public_dns")
def _public_dns(monkeypatch):
    """Names ending in .example resolve to a public address; everything else resolves as usual (no network for literals)."""
    real = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        if str(host).endswith(".example"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port or 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)


class _Web:
    """Stands in for httpx.get; honours follow_redirects the way httpx does, so main's behaviour is reproduced.

    Any address it has no page for answers like an internal service would."""

    def __init__(self, pages):
        self.pages = pages
        self.fetched = []

    def get(self, url, follow_redirects=False, **_kwargs):
        while True:
            self.fetched.append(url)
            response = self.pages.get(url) or _Response(200, "<title>internal</title>internal-only-data")
            location = response.headers.get("location")
            if not (follow_redirects and location) or len(self.fetched) > 20:
                response.url = url
                return response
            url = urljoin(url, location)


@pytest.fixture(name="local_server")
def _local_server():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # pylint: disable=invalid-name  # BaseHTTPRequestHandler dispatches on this exact name
            hits.append(self.path)
            body = b"<html><head><title>INTERNAL</title></head><body>internal-only-data</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):  # pylint: disable=arguments-differ  # the test does not need the server's request log
            """Keep pytest output quiet."""

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port, hits
        server.shutdown()


def test_a_page_on_127_0_0_1_is_refused_before_any_request(researcher, local_server):
    port, hits = local_server
    with pytest.raises(ValueError, match="non-public"):
        researcher.fetch({"url": f"http://127.0.0.1:{port}/latest/meta-data/"}, _Task())
    assert not hits


@pytest.mark.parametrize("url", [
    "http://localhost/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/admin",
    "http://192.168.1.1/",
    "http://100.64.0.1/",
    "http://0.0.0.0/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://[fd00::1]/",
    "http://2130706433/",
])
def test_internal_hosts_are_refused(researcher, monkeypatch, url):
    web = _Web({})
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    with pytest.raises(ValueError, match="non-public"):
        researcher.fetch({"url": url}, _Task())
    assert not web.fetched


def test_a_name_with_any_private_address_is_refused(researcher, monkeypatch):
    def mixed(_host, port, *_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port or 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", mixed)
    web = _Web({})
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    with pytest.raises(ValueError, match="non-public"):
        researcher.fetch({"url": "https://rebind.example/"}, _Task())
    assert not web.fetched


@pytest.mark.usefixtures("public_dns")
def test_a_redirect_to_cloud_metadata_is_refused_before_it_is_fetched(researcher, monkeypatch):
    metadata = "http://169.254.169.254/latest/meta-data/iam/"
    web = _Web({
        "https://news.example/story": _Response(302, location=metadata),
        metadata: _Response(200, "<title>creds</title>secret"),
    })
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    with pytest.raises(ValueError, match="non-public"):
        researcher.fetch({"url": "https://news.example/story"}, _Task())
    assert web.fetched == ["https://news.example/story"]


@pytest.mark.usefixtures("public_dns")
def test_public_redirects_are_followed_and_the_final_url_reported(researcher, monkeypatch):
    web = _Web({
        "http://news.example/a": _Response(301, location="/b"),
        "http://news.example/b": _Response(307, location="https://www.news.example/c"),
        "https://www.news.example/c": _Response(200, PAGE),
    })
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    result = researcher.fetch({"url": "http://news.example/a"}, _Task())
    assert web.fetched == ["http://news.example/a", "http://news.example/b", "https://www.news.example/c"]
    assert result.payload["url"] == "https://www.news.example/c"
    assert result.payload["title"] == "Hello"
    assert result.payload["text"] == "public page text"


@pytest.mark.usefixtures("public_dns")
def test_a_redirect_loop_stops(researcher, monkeypatch):
    web = _Web({"https://loop.example/": _Response(302, location="https://loop.example/")})
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    with pytest.raises(ValueError, match="redirects"):
        researcher.fetch({"url": "https://loop.example/"}, _Task())
    assert len(web.fetched) == researcher.MAX_REDIRECTS + 1


@pytest.mark.usefixtures("public_dns")
def test_negative_max_chars_is_refused_instead_of_cutting_from_the_end(researcher, monkeypatch):
    web = _Web({"https://news.example/": _Response(200, PAGE)})
    monkeypatch.setattr(researcher.httpx, "get", web.get)
    with pytest.raises(ValueError, match="max_chars"):
        researcher.fetch({"url": "https://news.example/", "max_chars": -5}, _Task())
    assert not web.fetched
    assert researcher.fetch({"url": "https://news.example/", "max_chars": 6}, _Task()).payload["text"] == "public"


def test_non_http_schemes_are_still_refused(researcher):
    with pytest.raises(ValueError, match="only http"):
        researcher.fetch({"url": "file:///etc/passwd"}, _Task())
