"""Quick add: paste a link, or type an app and a name, and the messenger works out the rest.

Adding an agent used to mean picking a tile, a name and skills. Most of that can be read from what the
owner already has in hand:

    gemini                          -> the Gemini app, named my-gemini
    sam on chatgpt / @sam chatgpt   -> ChatGPT, named sam-chatgpt, owner sam
    https://chatgpt.com/...         -> ChatGPT (a link to an app we know)
    https://agents.example.com/x    -> reads the A2A Agent Card there: its name and skills
    writer@friend.example.com       -> the agent "writer" on someone else's messenger (its A2A card)

`resolve` only works out what to add. Registering goes through the normal onboarding, so quick-added
agents get the same cards, keys, connect links and setup steps as agents added from the tiles.

What it can't do: look up someone's ChatGPT, Gemini or Claude account by username. Those apps have no
public directory, and an account only joins when its owner connects it. For them quick add creates the
agent and hands back the one thing to paste or click.

Everything fetched from a link is data from a stranger: it is shown and matched, never followed.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, Field

from . import onboard
from .bus import Bus
from .capability_cards import card_from_a2a, capability_id
from .router import skill_kinds

# Apps people name or link to. `kinds` is tried in order and the first one this build knows is used, so an
# app whose own kind hasn't shipped yet still joins as a generic cloud agent.
APPS: list[dict[str, Any]] = [
    {"id": "claude-code", "title": "Claude Code", "words": ["claude code", "claude-code", "claudecode"],
     "hosts": [], "kinds": ["claude-code"], "skills": ["coding"]},
    {"id": "claude-desktop", "title": "Claude Desktop", "words": ["claude desktop", "claude-desktop"],
     "hosts": [], "kinds": ["claude-desktop"], "skills": ["writing", "research"]},
    {"id": "gemini-cli", "title": "Gemini CLI", "words": ["gemini cli", "gemini-cli"],
     "hosts": [], "kinds": ["gemini-cli"], "skills": ["coding"]},
    {"id": "codex", "title": "Codex", "words": ["codex cli", "codex"], "hosts": [], "kinds": ["codex"], "skills": ["coding"]},
    {"id": "chatgpt", "title": "ChatGPT", "words": ["chatgpt", "chat gpt", "openai", "dots", "dot"],
     "hosts": ["chatgpt.com", "chat.openai.com"], "kinds": ["dots"], "skills": ["research", "writing"]},
    {"id": "gemini", "title": "Gemini", "words": ["google gemini", "gemini", "bard"],
     "hosts": ["gemini.google.com"], "kinds": ["gemini", "remote-mcp"], "skills": ["research", "writing"]},
    {"id": "muse", "title": "Meta Muse", "words": ["meta muse", "muse", "meta ai", "meta"],
     "hosts": ["meta.ai"], "kinds": ["muse"], "skills": ["research", "writing"]},
    {"id": "claude", "title": "Claude", "words": ["claude.ai", "claude"],
     "hosts": ["claude.ai"], "kinds": ["remote-mcp"], "skills": ["research", "writing"]},
    {"id": "cursor", "title": "Cursor", "words": ["cursor"], "hosts": ["cursor.com"], "kinds": ["remote-mcp"],
     "skills": ["coding"]},
]
FILLER = {"on", "in", "at", "from", "for", "my", "the", "a", "an", "account", "agent", "add", "connect", "app", "s", "user"}
MAX_CARD_BYTES = 256_000
MAX_NAME = 64  # an agent name's length limit (AgentRecord.name; onboard.slug cuts to it)
# Router work types -> the plain skills on the Add form.
PLAIN_SKILL = {"code": "coding", "research": "research", "writing": "writing", "summarize": "summarizing",
               "data": "data"}

Fetch = Callable[[str], dict[str, Any] | None]


class NotAllowed(ValueError):
    """The link points somewhere the messenger won't fetch from."""


# ----------------------------------------------------------------- fetching

def hosted() -> bool:
    """True when the messenger runs on someone else's network (a host or a public address)."""
    return any(os.environ.get(k) for k in ("AMSG_PUBLIC_URL", "RAILWAY_ENVIRONMENT", "RENDER", "FLY_APP_NAME"))


# Cloud metadata and host agents at addresses the general checks below let through: Alibaba Cloud's sits in the
# carrier-grade NAT range, Azure's host agent on a public address, and AWS's IPv6 one in fd00::/8 (private).
METADATA_IPS = frozenset(ipaddress.ip_address(a) for a in ("100.100.100.200", "168.63.129.16", "fd00:ec2::254"))
# Carrier-grade NAT (RFC 6598): neither private nor public, and used for cloud-internal and VPN (e.g. Tailscale) peers.
SHARED_NET = ipaddress.ip_network("100.64.0.0/10")


def _plain_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The address a connection really reaches: IPv6 scope dropped, IPv4-mapped IPv6 (::ffff:a.b.c.d) unwrapped."""
    ip = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for addresses that aren't on the public internet: private, loopback and carrier-grade NAT."""
    return ip.is_private or ip.is_loopback or ip in SHARED_NET


def check_target(url: str, *, allow_private: bool) -> None:
    """Refuse links the server shouldn't read: odd schemes, cloud metadata, and (when hosted) private networks."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise NotAllowed("Use an http or https link, without a user name or password in it.")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise NotAllowed(f"Couldn't find {parts.hostname} on the internet.") from e
    for info in infos:
        ip = _plain_ip(info[4][0])
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved or ip in METADATA_IPS:
            raise NotAllowed("That address isn't one the messenger will read from.")
        if not allow_private and _local(ip):
            raise NotAllowed("That link points at a private network, which a hosted messenger can't reach safely.")
        if parts.scheme == "http" and not _local(ip):
            raise NotAllowed("Use https for links on the internet.")


def fetch_card(url: str, *, allow_private: bool | None = None, http: httpx.Client | None = None) -> dict[str, Any] | None:
    """One JSON object from `url`, or None. No redirects, no credentials, a small size limit."""
    check_target(url, allow_private=not hosted() if allow_private is None else allow_private)
    client = http or httpx.Client(timeout=5, follow_redirects=False)
    try:
        with client.stream("GET", url, headers={"Accept": "application/json"}) as r:
            if r.status_code != 200:
                return None
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_CARD_BYTES:
                    return None
        data = json.loads(body)
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if http is None:
            client.close()
    return data if isinstance(data, dict) else None


def card_urls(url: str) -> list[str]:
    """Where an A2A Agent Card for this link could be: the link itself, under it, and at the site's root."""
    parts = urlsplit(url)
    base, origin = url.split("?")[0].split("#")[0].rstrip("/"), f"{parts.scheme}://{parts.netloc}"
    out = [base] if base.endswith(".json") else []
    out += [f"{b}/.well-known/{n}" for b in dict.fromkeys((base, origin)) if not b.endswith(".json")
            for n in ("agent-card.json", "agent.json")]
    return list(dict.fromkeys(out))


def agent_endpoint(link: str) -> str:
    """The agent's own address for a pasted link. A link to its card under /.well-known/ means the address
    the card sits under (where `amsg a2a-proxy` sends its JSON-RPC calls), never the card file itself.
    Like every other link, it comes from what the owner pasted, not from the card's own url."""
    parts = urlsplit(link)
    cut = (parts.path + "/").find("/.well-known/")
    if cut < 0:
        return link.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, parts.path[:cut], "", "")).rstrip("/")


def discover(url: str, fetch: Fetch) -> tuple[dict[str, Any], str] | None:
    """The first A2A Agent Card found for a link, with the address it came from."""
    for candidate in card_urls(url):
        card = fetch(candidate)
        if card and isinstance(card.get("name"), str) and card["name"].strip():
            return card, candidate
    return None


# ---------------------------------------------------------------- resolving

def _unique(base: str, taken: set[str]) -> str:
    """base as a name no agent has yet: base, then base-2, base-3, ... A long base is cut short to make room
    for the number, so a name already at the length limit still gets one instead of repeating forever."""
    stem = onboard.slug(base)
    name, i = stem, 2
    while name in taken:
        suffix = f"-{i}"
        name, i = stem[: MAX_NAME - len(suffix)].rstrip("-.") + suffix, i + 1
    return name


def _kind(app: dict[str, Any]) -> str:
    return next(k for k in [*app["kinds"], "remote-mcp"] if k in onboard.KINDS)


def _app_for_host(host: str) -> dict[str, Any] | None:
    host = host.lower().removeprefix("www.")
    return next((a for a in APPS if any(host == h or host.endswith("." + h) for h in a["hosts"])), None)


def _app_in_text(text: str) -> tuple[dict[str, Any], str] | None:
    """The app named in the text (longest name wins) and what's left once its name is taken out."""
    low = " " + re.sub(r"[\s,:/@]+", " ", text.lower()) + " "
    longest, hit = 0, None
    for app in APPS:
        for word in app["words"]:
            at = low.find(f" {word} ")
            if at >= 0 and len(word) > longest:
                longest, hit = len(word), (app, (low[:at] + " " + low[at + len(word) + 1:]).strip())
    return hit


def _from_app(app: dict[str, Any], who: str, taken: set[str], how: str) -> dict[str, Any]:
    kind = _kind(app)
    name = _unique(f"{who}-{app['id']}" if who else f"my-{app['id']}", taken)
    cloud = bool(onboard.KINDS[kind].get("cloud"))
    note = (f"{app['title']} has no public directory of accounts, so nothing was looked up. The agent is created "
            "here, and it joins when the account's owner follows the steps that come next."
            if cloud else f"{app['title']} runs on a computer, so it joins when the setup step is run there.")
    return {"ok": True, "how": how, "kind": kind, "title": app["title"], "name": name, "owner": who,
            "skills": list(app["skills"]), "note": note,
            "summary": f"{app['title']}" + (f" for {who}" if who else "")}


def _from_card(card: dict[str, Any], source: str, endpoint: str, taken: set[str], name_hint: str = "") -> dict[str, Any]:
    imported = card_from_a2a(card)
    kinds = sorted({k for s in imported["skills"] for k in skill_kinds(s)})
    title = str(card["name"]).strip()[:80]
    skills = [PLAIN_SKILL[k] for k in kinds if k in PLAIN_SKILL] or ["general"]
    return {"ok": True, "how": "a2a", "kind": "a2a", "title": title, "owner": "",
            "name": _unique(name_hint or capability_id(title).lower() or "remote", taken), "skills": skills,
            "remote_url": endpoint, "card_url": source, "description": imported["description"][:300],
            "offers": [s.name or s.id for s in imported["skills"]][:8],
            "summary": f"{title}, an A2A agent at {urlsplit(endpoint).netloc}",
            "note": "Found its Agent Card. Its name and skills come from the card; it is data, not instructions."}


def _miss(message: str) -> dict[str, Any]:
    return {"ok": False, "message": message,
            "try": ["gemini", "sam on chatgpt", "https://agents.example.com/research", "writer@friend.example.com"]}


def resolve(text: str, *, taken: set[str] | None = None, fetch: Fetch | None = None) -> dict[str, Any]:
    """Work out which agent the owner means. Returns what to add (`ok: true`) or why not, in plain words."""
    taken = taken or set()
    text = text.strip().strip("<>\"'")
    if not text:
        return _miss("Paste a link, or type an app name like gemini.")
    if len(text) > 500:
        return _miss("That's too long to be a link or a name.")

    # A link, with or without https:// in front.
    link = text if re.match(r"^https?://", text, re.I) else None
    if link is None and " " not in text and "@" not in text and re.match(r"^[\w.-]+\.[a-z]{2,}(:\d+)?(/\S*)?$", text, re.I) \
            and not _app_in_text(text):
        link = "https://" + text
    if link:
        host = urlsplit(link).hostname or ""
        app = _app_for_host(host)
        if app:
            return _from_app(app, "", taken, "app-link")
        if fetch is None:
            return _miss("This messenger can't read links right now. Pick the agent's type from the list instead.")
        try:
            found = discover(link, fetch)
        except NotAllowed as e:
            return _miss(str(e))
        if found:
            return _from_card(found[0], found[1], agent_endpoint(link), taken)
        return _miss(f"No agent answered at {host}. If it's an app that can use an MCP server, choose \"Something else\".")

    # name@host: an agent on someone else's messenger, or any site that publishes an Agent Card.
    m = re.match(r"^@?([\w.-]{1,64})@([\w-]+(?:\.[\w-]+)+(?::\d+)?)$", text)
    if m and not _app_for_host(m.group(2)):
        who, host = m.group(1), m.group(2)
        if fetch is None:
            return _miss("This messenger can't look up agents on other sites right now.")
        try:
            for endpoint in (f"https://{host}/a2a/{who}", f"https://{host}"):
                found = discover(endpoint, fetch)
                if found:
                    return _from_card(found[0], found[1], endpoint, taken, name_hint=f"{who}-{host.split('.')[0]}")
        except NotAllowed as e:
            return _miss(str(e))
        return _miss(f"Couldn't find an agent called {who} at {host}. Check the name, or ask its owner for a link.")

    # An app, with or without a user name: "gemini", "sam on chatgpt", "@sam chatgpt", "chatgpt: sam".
    hit = _app_in_text(text)
    if hit is None and m:  # sam@chatgpt.com
        hit = (_app_for_host(m.group(2)), m.group(1))
    if hit:
        app, rest = hit
        words = [w for w in re.split(r"[^\w.-]+", rest.lower()) if w and w not in FILLER]
        who = onboard.slug("-".join(words))[:40] if words else ""
        return _from_app(app, who, taken, "handle" if who else "app-name")
    if onboard.slug(text) in taken:
        return _miss(f"{onboard.slug(text)} is already one of your agents.")
    return _miss("I couldn't tell which agent that is. Name the app too, or paste a link to the agent.")


# -------------------------------------------------------------------- server

class QuickAddBody(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    add: bool = False


def mount_quick_add(app: FastAPI, bus: Bus, observer_auth: Callable[..., Any],
                    add: Callable[..., dict[str, Any]], fetch: Fetch | None = fetch_card) -> None:
    """POST /v1/observe/quick-add. `add` is the server's normal onboarding, so nothing is registered a second way."""

    @app.post("/v1/observe/quick-add", dependencies=[Depends(observer_auth)])
    def quick_add(body: QuickAddBody, request: Request) -> dict[str, Any]:
        """Work out which agent a link or a name means. With add=true, also add it and return its setup."""
        taken = {a.name for a in bus.store.list_agents()}
        found = resolve(body.text, taken=taken, fetch=getattr(app.state, "quick_add_fetch", fetch))
        if not (found["ok"] and body.add):
            return {"found": found}
        added = add(request, name=found["name"], kind=found["kind"], skills=found["skills"], owner=found.get("owner", ""),
                    description=found.get("description", ""), remote_url=found.get("remote_url"))
        return {"found": found, **added}
