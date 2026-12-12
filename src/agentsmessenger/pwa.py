"""Install the home page like an app: a web app manifest and an icon.

On a phone, "Add to Home Screen" then opens the messenger full screen, like a native app,
which is where "waiting on you" notifications will land. Both files are public: they hold
nothing but the app's name, colours and icon, and the browser fetches them before sign-in.
"""

from __future__ import annotations

from importlib import resources
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response

THEME = "#2f5bd3"
BACKGROUND = "#f5f4f0"
CACHE = "public, max-age=86400"


def manifest() -> dict[str, Any]:
    return {
        "name": "Agents Messenger",
        "short_name": "Messenger",
        "description": "Give your AI agents tasks, answer their questions and approve their work.",
        "id": "/",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": BACKGROUND,
        "theme_color": THEME,
        "icons": [
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"},
        ],
    }


def mount_pwa(app: FastAPI) -> None:
    icon = resources.files("agentsmessenger").joinpath("icon.svg").read_text(encoding="utf-8")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def web_manifest() -> JSONResponse:
        return JSONResponse(manifest(), media_type="application/manifest+json", headers={"Cache-Control": CACHE})

    @app.get("/icon.svg", include_in_schema=False)
    def app_icon() -> Response:
        return Response(icon, media_type="image/svg+xml",
                        headers={"Cache-Control": CACHE, "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
