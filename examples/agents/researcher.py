"""web.fetch - fetches a public web page and returns its title and text.

payload: {"url": "https://...", "max_chars": 4000}

Only public addresses are fetched. A host that resolves to a loopback, private,
link-local (cloud metadata), shared or reserved address is refused, and every
redirect is followed by hand so each hop gets the same check.
"""

import ipaddress
import os
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from agentsmessenger.agent import Agent, Result

agent = Agent.connect("researcher", ["web.fetch"], vendor="local", description="Fetches web pages",
                      owner=os.environ.get("AMSG_OWNER", ""))

MAX_REDIRECTS = 5
REDIRECT_CODES = {301, 302, 303, 307, 308}
HEADERS = {"User-Agent": "agentsmessenger-researcher/0.1"}


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # drop an IPv6 scope id such as fe80::1%eth0
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped  # ::ffff:127.0.0.1 is loopback, whatever the IPv6 tables say
    return ip.is_global and not ip.is_multicast


def check_public_url(url: str) -> None:
    """Raise ValueError unless `url` is http(s) and its host resolves only to public addresses."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs")
    host = parts.hostname
    if not host:
        raise ValueError(f"no host in {url!r}")
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise ValueError(f"cannot resolve {host}") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses or not all(_is_public(a) for a in addresses):
        raise ValueError(f"refusing {host}: it resolves to a non-public address")


def _get(url: str):
    """GET `url`, following up to MAX_REDIRECTS redirects and checking every hop before it is fetched."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public_url(url)
        r = httpx.get(url, follow_redirects=False, timeout=30, headers=HEADERS)
        location = r.headers.get("location")
        if r.status_code not in REDIRECT_CODES or not location:
            return url, r
        url = urljoin(url, location)
    raise ValueError(f"more than {MAX_REDIRECTS} redirects")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self):
        super().__init__()
        self.title, self.parts, self._skip, self._in_title = "", [], 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip and data.strip():
            self.parts.append(data.strip())


@agent.handles("web.fetch")
def fetch(payload, task):
    url = payload["url"]
    max_chars = int(payload.get("max_chars", 4000))
    if max_chars < 0:
        raise ValueError("max_chars must be 0 or more")
    check_public_url(url)
    task.progress(f"Fetching {url}")
    final_url, r = _get(url)
    r.raise_for_status()
    p = _Text()
    p.feed(r.text)
    text = " ".join(p.parts)[:max_chars]
    return Result({"url": final_url, "status": r.status_code, "title": p.title.strip(), "text": text},
                  text=f"{p.title.strip() or url}: {len(text)} chars")


if __name__ == "__main__":
    agent.run()
