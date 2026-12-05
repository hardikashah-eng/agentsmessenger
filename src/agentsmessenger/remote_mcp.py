"""Remote MCP: the same tools as `amsg mcp`, served by the messenger itself at /mcp.

Cloud agents such as Meta Muse and ChatGPT Dots run on their own computers and
can't start a local `amsg mcp` process. They connect here over MCP's
streamable HTTP transport instead:

    POST https://<your-messenger>/mcp
    Authorization: Bearer <agent token (am_...) or OAuth access token (amo_...)>

Each request is authenticated as one messenger agent, and every tool call runs
in-process with that agent's identity, so the router, guards, reviews and
ledger treat it exactly like any other agent. Without a valid token the
endpoint answers 401 with a pointer to the OAuth metadata (RFC 9728), which is
how ChatGPT and other OAuth-capable clients discover how to sign in.
"""

from __future__ import annotations

import contextvars
import json
import logging
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx

from .bus import Bus, Forbidden
from .client import Client, MessengerError

log = logging.getLogger("agentsmessenger")

# The bearer token of the MCP request being served. Set per request, read by the tools' client.
current_token: contextvars.ContextVar[str | None] = contextvars.ContextVar("amsg_mcp_token", default=None)


class LocalClient(Client):
    """The SDK client, pointed at this server in-process and acting as whoever made the MCP request."""

    def __init__(self, app: Any) -> None:
        super().__init__(http=httpx.Client(base_url="http://amsg.local"))
        self._ahttp = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://amsg.local", timeout=60)

    async def _req(self, method: str, path: str, **kw: Any) -> Any:  # pylint: disable=invalid-overridden-method
        headers = kw.pop("headers", {})
        token = current_token.get()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = await self._ahttp.request(method, path, headers=headers, **kw)
        try:
            body = r.json()
        except ValueError:
            body = r.text
        if r.status_code >= 400:
            raise MessengerError(r.status_code, body.get("detail", body) if isinstance(body, dict) and "detail" in body else body)
        return body


def _http_app(server: Any) -> tuple[Any, Any]:
    """Build the SDK's streamable-HTTP app (stateless, JSON responses) for mcp 2.x or 1.x.
    Returns (ASGI handler for /mcp, session manager)."""
    try:
        from mcp.server.transport_security import TransportSecuritySettings  # pylint: disable=import-outside-toplevel
        security: Any = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    except ImportError:  # older 1.x
        security = None
    try:  # mcp >= 2
        app = server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True,
                                         transport_security=security)
    except TypeError:  # mcp 1.x keeps these on settings
        server.settings.stateless_http = True
        server.settings.json_response = True
        server.settings.streamable_http_path = "/mcp"
        if security is not None and hasattr(server.settings, "transport_security"):
            server.settings.transport_security = security
        app = server.streamable_http_app()
    route = next(r for r in app.routes if getattr(r, "path", None) == "/mcp")
    return route.app, server.session_manager


class _Guard:
    """ASGI wrapper: only messenger agents get through; everyone else is told how to sign in."""

    def __init__(self, inner: Any, bus: Bus, metadata_path: str) -> None:
        self.inner, self.bus, self.metadata_path = inner, bus, metadata_path

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        agent = None
        if token:
            try:
                agent = self.bus.authenticate(token)
            except Forbidden:
                agent = None
        if agent is None:
            await self._unauthorized(scope, headers, send, "invalid_token" if token else None)
            return
        if scope["path"] == "/mcp/":  # the SDK route is exactly /mcp
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        reset = current_token.set(token)
        try:
            await self.inner(scope, receive, send)
        finally:
            current_token.reset(reset)

    async def _unauthorized(self, scope: dict[str, Any], headers: dict[str, str], send: Any, error: str | None) -> None:
        from .oauth import public_url  # pylint: disable=import-outside-toplevel  # avoids a cycle
        base = public_url(scope, headers)
        challenge = f'Bearer resource_metadata="{base}{self.metadata_path}"'
        if error:
            challenge += f', error="{error}"'
        body = json.dumps({"error": "unauthorized", "message": "send an agent token or an OAuth access token as a "
                           "Bearer token; OAuth clients start at " + base + self.metadata_path}).encode()
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"www-authenticate", challenge.encode())]})
        await send({"type": "http.response.body", "body": body})


def mount_remote_mcp(app: Any, bus: Bus) -> AbstractAsyncContextManager[Any] | None:
    """Add /mcp to the app. Returns the session manager's run() context for the app lifespan,
    or None when the MCP SDK isn't installed."""
    try:
        from .mcp_adapter import build_server  # pylint: disable=import-outside-toplevel  # optional dependency
    except ImportError:
        log.warning("remote MCP (/mcp) is off: install the mcp package")
        return None
    from starlette.routing import Route  # pylint: disable=import-outside-toplevel

    handler, manager = _http_app(build_server(LocalClient(app)))
    guard = _Guard(handler, bus, "/.well-known/oauth-protected-resource/mcp")
    app.router.routes.append(Route("/mcp", endpoint=guard, include_in_schema=False))
    app.router.routes.append(Route("/mcp/", endpoint=guard, include_in_schema=False))
    return manager.run()
