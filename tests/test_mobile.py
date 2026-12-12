"""Mobile-friendly home page: installable (manifest and icon), thumb-sized targets, no zoom on focus."""

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from importlib import resources

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.pwa import manifest
from agentsmessenger.server import create_app


def client() -> TestClient:
    return TestClient(create_app(Bus(Store()), observer_token="obs_test", tick_seconds=0))


class Head(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, list[str]] = {}
        self.links: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and "name" in a:
            self.meta.setdefault(a["name"], []).append(a.get("content") or "")
        if tag == "link":
            self.links[a["rel"]] = a["href"]


def home_html() -> str:
    return resources.files("agentsmessenger").joinpath("home.html").read_text(encoding="utf-8")


def mobile_css() -> str:
    css = home_html()
    start = css.index("@media (max-width:600px){")
    depth, i = 0, start
    while True:  # the block ends where its braces balance
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        i += 1
        if depth == 0 and css[i - 1] == "}":
            return css[start:i]


def test_manifest_is_served_without_sign_in():
    http = client()
    r = http.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m == manifest()
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["scope"] == "/"
    assert {i["purpose"] for i in m["icons"]} == {"any", "maskable"}
    assert re.fullmatch(r"#[0-9a-f]{6}", m["theme_color"]) and re.fullmatch(r"#[0-9a-f]{6}", m["background_color"])
    assert len(m["short_name"]) <= 12  # fits under an icon on a home screen


def test_icon_is_a_square_svg_with_safe_headers():
    r = client().get("/icon.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert r.headers["x-content-type-options"] == "nosniff" and "default-src 'none'" in r.headers["content-security-policy"]
    root = ET.fromstring(r.text)
    assert root.tag.endswith("svg") and root.attrib["viewBox"] == "0 0 512 512"
    assert not any(el.tag.endswith("script") for el in root.iter())
    assert "max-age" in r.headers["cache-control"]


def test_home_page_links_the_manifest_and_supports_notches():
    head = Head()
    head.feed(home_html())
    assert head.links["manifest"] == "/manifest.webmanifest" and head.links["icon"] == "/icon.svg"
    assert "viewport-fit=cover" in head.meta["viewport"][0]
    assert len(head.meta["theme-color"]) == 2  # light and dark
    assert head.meta["apple-mobile-web-app-capable"] == ["yes"]
    page = client().get("/")
    assert page.status_code == 200 and 'rel="manifest"' in page.text


def test_phone_layout_rules():
    css = mobile_css()
    assert "button{min-height:44px" in css and "button.small{min-height:44px" in css  # Apple HIG touch targets
    assert re.search(r"textarea,input\[type=text\],input\[type=password\],select\{font-size:16px", css)  # no iOS zoom
    assert "env(safe-area-inset-bottom)" in css and "env(safe-area-inset-left)" in css
    assert "#waiting{order:-1}" in css  # what needs you comes first on a phone
    assert ".agents{grid-template-columns:1fr}" in css
    assert "dialog{width:100%" in css and "92dvh" in css  # dialogs become bottom sheets


def test_waiting_count_shows_in_the_title_and_app_badge():
    html = home_html()
    body = html[html.index("function renderWaiting()"):]
    assert "document.title" in body[:400] and "setAppBadge" in body[:400] and "clearAppBadge" in body[:400]
