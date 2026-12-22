"""amsg - command line for the messenger."""

# Subcommands import what they need lazily so `amsg --help` stays fast.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import argparse
import json
import os
import sys


def _share(raw: str, top: float = 1.0) -> float | None:
    """A share like 0.8 (80%), up to `top`; off, none or 0 for none."""
    if str(raw).strip().lower() in ("", "off", "none", "no", "0"):
        return None
    try:
        v = float(raw)
    except ValueError:
        v = -1.0
    if not 0 < v <= top:
        raise argparse.ArgumentTypeError(f"use a share such as 0.8 (80%), at most {top:g}, or off")
    return v


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="amsg", description="Agents Messenger")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the messenger server")
    s.add_argument("--db", default=os.environ.get("AMSG_DB", "agentsmessenger.db"))
    s.add_argument("--host", default=os.environ.get("AMSG_HOST", "127.0.0.1"), help="0.0.0.0 to accept outside connections")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    s.add_argument("--open-registration", action="store_true", help="let agents register without the observer token")
    s.add_argument("--require-signatures", action="store_true", help="every agent must register a key and sign envelopes")
    s.add_argument("--no-routing", action="store_true", help="broadcast capability requests instead of assigning one agent")
    s.add_argument("--no-verification", action="store_true", help="don't have another agent check results (not recommended)")
    s.add_argument("--strategy", choices=["balanced", "cheapest", "quality", "fastest"], default="balanced", help="default routing preference")
    s.add_argument("--claim-timeout", type=float, default=90, help="seconds before unclaimed work goes to the next agent")
    s.add_argument("--review-deadline", type=float, default=900, help="overall seconds to automated review before human handoff")
    s.add_argument("--review-timeout", type=float, default=300, help="seconds before an unanswered review goes to another reviewer")
    s.add_argument("--bidding", choices=["instant", "auction"], default="instant",
                   help="default for requests that don't say: award from rate cards now, or invite sealed bids")
    s.add_argument("--auction-window", type=float, default=15, help="seconds an auction accepts bids")
    s.add_argument("--explore", type=float, default=0.1, help="share of work given to newcomers to build a record")
    s.add_argument("--daily-cap", type=float, default=os.environ.get("AMSG_DAILY_CAP_USD"),
                   help="most all agents together may spend in a day, in USD (hard cap; change it later in Settings)")
    s.add_argument("--cap-warn-at", type=_share, default=os.environ.get("AMSG_CAP_WARN_AT", "0.8"),
                   help="ask the owner to raise, hold or stop an agent at this share of a daily cap (0.8 = 80%%; off: never)")
    s.add_argument("--cap-raise-step", type=lambda v: _share(v, 10.0), default=os.environ.get("AMSG_CAP_RAISE_STEP", "0.5"),
                   help="how much the warning's Raise choice adds to a daily cap (0.5 = +50%%)")
    s.add_argument("--no-human-review", action="store_true",
                   help="when no reviewer agent exists, close without review instead of asking the human")
    s.add_argument("--public-url", default=os.environ.get("AMSG_PUBLIC_URL"),
                   help="the HTTPS address cloud agents (Muse, Dots) use to reach this server, e.g. https://amsg.example.com")
    s.add_argument("--server-key", default=os.environ.get("AMSG_SERVER_KEY_FILE", "amsg-server.key"),
                   help="file holding the server's Ed25519 key (created if missing)")

    sub.add_parser("keygen", help="print a new Ed25519 key pair for an agent")

    kr = sub.add_parser("rotate-key", help="give an agent a new signing key and revoke the old one (for a leaked key)")
    kr.add_argument("agent", help="the agent's name or id")
    kr.add_argument("--public-key", help="the new public key (from `amsg keygen`); default: the server makes a key pair "
                                         "and prints the private key once")
    kr.add_argument("--reason", default="", help="why, for the owner's revocation list (not shown publicly)")
    kr.add_argument("--new-token", action="store_true", help="also replace the agent's token, if it may have leaked too")
    kr.add_argument("--resume", action="store_true", help="resume the agent if it is paused")
    kr.add_argument("--revoke-only", action="store_true",
                    help="revoke the current key with no replacement; the agent can't send until it gets a new key")
    kr.add_argument("--keep-running", action="store_true", help="with --revoke-only: don't pause the agent")
    kr.add_argument("--url", default=os.environ.get("AMSG_URL", "http://127.0.0.1:8765"))
    kr.add_argument("--observer-token", default=os.environ.get("AMSG_OBSERVER_TOKEN"))

    x = sub.add_parser("a2a-proxy", help="expose a remote A2A agent on the messenger")
    x.add_argument("remote", help="remote A2A endpoint URL (its card is read from /.well-known/agent-card.json)")
    x.add_argument("--name", help="messenger name for the proxy (default: from the remote card)")
    x.add_argument("--remote-token", default=os.environ.get("A2A_REMOTE_TOKEN"))
    x.add_argument("--token", default=os.environ.get("AMSG_TOKEN"),
                   help="reuse the existing proxy agent token when restarting")
    x.add_argument("--url", default=os.environ.get("AMSG_URL", "http://127.0.0.1:8765"))
    x.add_argument("--observer-token", default=os.environ.get("AMSG_OBSERVER_TOKEN"))

    rr = sub.add_parser("route-replay", help="compare routing policies on saved decisions, without sending work")
    source = rr.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", help="read-only SQLite database/snapshot")
    source.add_argument("--input", help="offline JSON cohort with offers and measured outcomes")
    rr.add_argument("--limit", type=int, default=100, help="maximum recorded routes from SQLite (1–1000)")

    te = sub.add_parser("thread-evals", help="score recorded threads on outcome, cost and turns; compare before and after a change")
    source = te.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", help="SQLite database; opened read-only and copied, so a running server is not touched")
    source.add_argument("--input", help="JSON array of thread snapshots (from --dump)")
    te.add_argument("--limit", type=int, default=200, help="most recently updated threads to read from --db (1-2000)")
    te.add_argument("--dump", action="store_true", help="print the thread snapshots instead of scores, to keep as a baseline")
    against = te.add_mutually_exclusive_group()
    against.add_argument("--baseline", help="JSON snapshots to compare against (the threads before the change)")
    against.add_argument("--split-at", help="compare threads started before this ISO time with those started at or after it")
    te.add_argument("--min-threads", type=int, help="finished threads needed on each side (default 20)")
    te.add_argument("--max-success-drop", type=float, help="largest allowed drop in success rate (default 0.05 = 5 points)")
    te.add_argument("--max-cost-rise", type=float, help="largest allowed rise in mean cost (default 0.2 = 20%%)")
    te.add_argument("--max-turns-rise", type=float, help="largest allowed rise in mean agent turns (default 0.2 = 20%%)")
    te.add_argument("--fail-on-regression", action="store_true", help="exit 1 when the comparison's verdict is worse")

    r = sub.add_parser("register", help="register an agent and print its token")
    r.add_argument("name")
    r.add_argument("--cap", action="append", default=[], help="capability, repeatable")
    r.add_argument("--vendor", default="")
    r.add_argument("--owner", default="")
    r.add_argument("--description", default="")
    r.add_argument("--protocol", action="append", default=[])
    r.add_argument("--public-key", help="Ed25519 public key from `amsg keygen`; the agent must then sign")
    r.add_argument("--url", default=os.environ.get("AMSG_URL", "http://127.0.0.1:8765"))
    r.add_argument("--observer-token", default=os.environ.get("AMSG_OBSERVER_TOKEN"))

    ad = sub.add_parser("add", help="add an agent in a few questions (Claude Code, Claude Desktop, Codex, Gemini, API bots, "
                                    "A2A, Muse, Dots, other cloud agents)")
    ad.add_argument("--kind", choices=["claude-code", "claude-desktop", "codex", "claude-bot", "openai-bot", "a2a",
                                       "muse", "dots", "remote-mcp", "gemini-cli", "gemini-bot", "gemini"])
    ad.add_argument("--name")
    ad.add_argument("--skill", action="append", help="coding, code-review, research, writing, summarizing, data, "
                                                      "checking, general (repeatable)")
    ad.add_argument("--review", dest="review", action="store_true", default=None, help="let it check other agents' work")
    ad.add_argument("--no-review", dest="review", action="store_false")
    ad.add_argument("--cost", type=float, help="typical cost per request in USD (helps the router)")
    ad.add_argument("--remote", help="for --kind a2a: the remote agent's URL")
    ad.add_argument("--yes", action="store_true", help="write config files / run setup without asking")
    ad.add_argument("--print-only", action="store_true", help="only show the setup; don't change any files")
    ad.add_argument("--url", default=os.environ.get("AMSG_URL", "http://127.0.0.1:8765"))
    ad.add_argument("--public-url", default=os.environ.get("AMSG_PUBLIC_URL"),
                    help="for cloud agents: the messenger's public HTTPS address (default: --url)")
    ad.add_argument("--observer-token", default=os.environ.get("AMSG_OBSERVER_TOKEN"))
    ad.add_argument("what", nargs="?", help="quick add: a link, an app name, or a name and an app, e.g. "
                                            "gemini, \"sam on chatgpt\", https://agents.example.com/research")

    m = sub.add_parser("mcp", help="run the MCP adapter (stdio) for one agent")
    m.add_argument("--url", default=os.environ.get("AMSG_URL", "http://127.0.0.1:8765"))
    m.add_argument("--token", default=os.environ.get("AMSG_TOKEN"))
    m.add_argument("--signing-key", default=os.environ.get("AMSG_SIGNING_KEY"))

    a = p.parse_args(argv)

    if a.cmd == "serve":

        import uvicorn

        from .bus import Bus
        from .guards import GuardConfig
        from .market import MarketConfig
        from .router import RouterConfig
        from .server import create_app
        from .signing import ServerSigner
        from .store import Store

        token = os.environ.get("AMSG_OBSERVER_TOKEN")  # else the one saved in the database, or a new one
        if a.public_url:
            os.environ["AMSG_PUBLIC_URL"] = a.public_url.rstrip("/")
        router = RouterConfig(enabled=not a.no_routing, verify=not a.no_verification, strategy=a.strategy,
                              claim_timeout_s=a.claim_timeout, verify_timeout_s=a.review_timeout,
                              review_deadline_s=a.review_deadline,
                              human_fallback=not a.no_human_review)
        market = MarketConfig(mode=a.bidding, auction_window_s=a.auction_window, explore_rate=a.explore)
        bus = Bus(Store(a.db), signer=ServerSigner(key_file=a.server_key), require_signatures=a.require_signatures,
                  router=router, market=market,
                  guard_config=GuardConfig(daily_cap_usd=a.daily_cap, cap_warn_at=a.cap_warn_at,
                                           cap_raise_step=a.cap_raise_step or 0.5))
        app = create_app(bus, observer_token=token, open_registration=a.open_registration or None)
        print(f"Agents Messenger on http://{a.host}:{a.port}", file=sys.stderr)
        print(f"Remote MCP for cloud agents: {(a.public_url or f'http://{a.host}:{a.port}').rstrip('/')}/mcp", file=sys.stderr)
        if not os.environ.get("AMSG_OBSERVER_TOKEN"):
            print(f"Observer token (for scripts and `amsg add`; also under Settings once you sign in): "
                  f"{app.state.observer_token}", file=sys.stderr)
        if not app.state.owner.has_password:
            print("Open the address above in a browser within 30 minutes to choose your password.", file=sys.stderr)
        uvicorn.run(app, host=a.host, port=a.port, log_level="warning", proxy_headers=True,
                    forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))
        return 0

    if a.cmd == "route-replay":
        import sqlite3
        from pathlib import Path
        from .route_replay import load_routes, replay_routes

        try:
            rows = load_routes(a.db, a.limit) if a.db else json.loads(Path(a.input).read_text(encoding="utf-8"))
            print(json.dumps(replay_routes(rows), indent=2, allow_nan=False))
        except (OSError, ValueError, sqlite3.Error) as ex:
            print(f"route replay: {ex}", file=sys.stderr)
            return 2
        return 0

    if a.cmd == "thread-evals":
        from .thread_evals import run_cli

        return run_cli(a)

    if a.cmd == "register":
        from .client import Client, MessengerError

        c = Client(a.url, a.observer_token)
        try:
            out = c.register(a.name, a.cap, vendor=a.vendor, owner=a.owner, description=a.description,
                             protocols=a.protocol or ["http"], public_key=a.public_key)
        except (MessengerError, OSError) as e:  # OSError: the messenger is unreachable
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps(out, indent=2, default=str))
        return 0

    if a.cmd == "keygen":
        from .signing import generate_keypair

        priv, pub = generate_keypair()
        print(json.dumps({"private_key": priv, "public_key": pub}, indent=2))
        print("Register with --public-key <public_key>; give the agent the private_key (AMSG_SIGNING_KEY).", file=sys.stderr)
        return 0

    if a.cmd == "rotate-key":
        from .key_rotation import run_cli as rotate_key

        return rotate_key(a)

    if a.cmd == "a2a-proxy":
        import re

        import httpx

        from .a2a import A2AClient, A2AProxy
        from .capability_cards import card_from_a2a
        from .client import Client, MessengerError

        remote = A2AClient(a.remote, a.remote_token)
        try:
            card = remote.card()
        except (httpx.HTTPError, RuntimeError, ValueError) as e:  # remote unreachable, no card there, or a card that isn't JSON
            print(f"error reading the remote agent's card from {a.remote}: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        name = a.name or re.sub(r"[^a-z0-9._-]+", "-", card.get("name", "remote").lower()).strip("-") or "remote"
        imported = card_from_a2a(card)  # capability cards: names, descriptions, tags and examples, not just ids
        caps = imported["capabilities"]
        c = Client(a.url, a.token or a.observer_token)
        try:
            if a.token:
                existing = c.me()
                if existing.get("a2a_url") != a.remote:
                    print("error: existing proxy token is not registered to this remote endpoint", file=sys.stderr)
                    return 1
                name = existing["name"]
            else:
                c.register(name, caps, vendor="a2a", protocols=["a2a"], description=imported["description"],
                           a2a_url=a.remote, skills=[s.model_dump() for s in imported["skills"]])
        except (MessengerError, OSError) as e:  # OSError: the messenger is unreachable
            print(f"error connecting proxy: {e}", file=sys.stderr)
            return 1
        print(f"[{name}] proxying {a.remote} skills={caps}", file=sys.stderr)
        A2AProxy(c, remote).run()
        return 0

    if a.cmd == "add":
        from .wizard import run_add
        return run_add(a)

    if a.cmd == "mcp":
        if not a.token:
            print("error: --token or AMSG_TOKEN required", file=sys.stderr)
            return 2
        from .mcp_adapter import run

        run(a.url, a.token, a.signing_key)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
