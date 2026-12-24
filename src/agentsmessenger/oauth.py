"""OAuth 2.1 for remote MCP clients (ChatGPT Dots, the Gemini app, Claude custom connectors, ...).

The messenger is its own authorization server. A connecting app:

1. hits /mcp without a token and gets 401 + a pointer to
   /.well-known/oauth-protected-resource/mcp (RFC 9728);
2. reads /.well-known/oauth-authorization-server (RFC 8414);
3. registers itself at /oauth/register (dynamic client registration, RFC 7591);
4. sends you to /oauth/authorize, a consent page where you pick which messenger
   agent the app will act as. You prove you own the messenger with the observer
   token (and can create the agent right there), or paste that agent's own token;
5. swaps the code for tokens at /oauth/token (PKCE S256 required; refresh tokens rotate).

Grant types: an app registers authorization_code (required) and, unless it says otherwise, refresh_token.
Only an app that registered refresh_token gets refresh tokens or may use that grant (RFC 6749 section 5.2,
unauthorized_client). Values the messenger doesn't support are dropped from the registration and the reply
lists what was kept (RFC 7591 section 2 lets the server replace requested metadata).

Access tokens (amo_...) authenticate as that agent everywhere, not just on /mcp.
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import re
import secrets
from datetime import timedelta
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import onboard
from .bus import Bus
from .guards import GuardError
from .home import public_url_guess
from .models import AgentCard, AgentRecord, utcnow
from .owner import Owner
from .store import Store

ACCESS_TTL = timedelta(hours=24)
REFRESH_TTL = timedelta(days=60)
CODE_TTL = timedelta(minutes=10)
SCOPE = "agent"
GRANT_TYPES = ("authorization_code", "refresh_token")
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def public_url(scope_or_request: Any, headers: dict[str, str] | None = None) -> str:
    """The messenger's address as callers see it: AMSG_PUBLIC_URL, else the proxy headers, else the request."""
    env = os.environ.get("AMSG_PUBLIC_URL", "").strip().rstrip("/") or public_url_guess()
    if env:
        return env
    if headers is None:  # a Starlette Request
        req = scope_or_request
        headers = {k.lower(): v for k, v in req.headers.items()}
        scheme = req.url.scheme
    else:
        scheme = scope_or_request.get("scheme", "http")
    proto = headers.get("x-forwarded-proto", scheme).split(",")[0].strip()
    host = headers.get("x-forwarded-host", headers.get("host", "localhost")).split(",")[0].strip()
    return f"{proto}://{host}"


def _redirect_ok(uri: str) -> bool:
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    if u.fragment:
        return False
    if u.scheme == "https":
        return bool(u.netloc)
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


def _err(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers=NO_STORE)


def _s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def read_owner_key(owner: Owner | None, key: str, who: str, is_observer: Callable[[str | None], bool]) -> str:
    """What the consent page's key box holds, as the owner's secret.

    "owner": the observer token or the owner's password. "throttled": too many wrong passwords from `who`.
    "other": anything else, such as an agent's own token (am_...) or a wrong password, which counts toward the
    throttle. The observer token is checked first: a token the operator chose (AMSG_OBSERVER_TOKEN, any shape)
    must never count as a wrong password, or using it locks the owner out of signing in.
    """
    if key and is_observer(key):
        return "owner"
    if owner is None or not key or key.startswith(("am_", "obs_")):
        return "other"
    if owner.throttled(who):
        return "throttled"
    if owner.check_password(key):
        return "owner"
    owner.failed(who)
    return "other"


def _guess_kind(client_name: str) -> str:
    n = client_name.lower()
    if "chatgpt" in n or "openai" in n or re.search(r"(?<![a-z0-9])dots?(?![a-z0-9])", n):  # whole word: not "Anecdote"
        return "dots"
    if re.search(r"(?<![a-z0-9])(?:muse|meta)(?![a-z0-9])", n):  # whole word: not "Metabase" or "Museum"
        return "muse"
    if "gemini" in n or "google" in n:
        return "gemini"
    return "remote-mcp"


def _registered_grants(raw: Any) -> tuple[list[str], str | None]:
    """The grant_types to store for a registering client, or why the request is refused.

    Omitted means both supported grants, as before. Unsupported values are dropped, not echoed back as if granted.
    """
    if not raw:
        return list(GRANT_TYPES), None
    if not isinstance(raw, list) or not all(isinstance(g, str) for g in raw):
        return [], "grant_types must be a list of strings"
    if "authorization_code" not in raw:
        return [], "authorization_code grant is required"
    return [g for g in GRANT_TYPES if g in raw], None


def _client_allows(client: dict[str, Any], grant: str) -> bool:
    """Whether a registered client may use a grant. A client stored without a grant_types list keeps both grants."""
    grants = client.get("grant_types")
    if isinstance(grants, str):  # older registrations could store a space-separated string
        grants = grants.split()
    elif not isinstance(grants, list):
        grants = list(GRANT_TYPES)
    return grant in GRANT_TYPES and grant in grants


def _mint_tokens(store: Store, client: dict[str, Any], agent_id: str, scope: str) -> dict[str, Any]:
    """Save and return a new access token, plus a refresh token only for clients that registered that grant."""
    now = utcnow()
    access = "amo_" + secrets.token_urlsafe(32)
    store.oauth_save_token(access, "access", client["client_id"], agent_id, scope, now + ACCESS_TTL)
    body: dict[str, Any] = {"access_token": access, "token_type": "Bearer",
                            "expires_in": int(ACCESS_TTL.total_seconds()), "scope": scope}
    if _client_allows(client, "refresh_token"):
        refresh = "amr_" + secrets.token_urlsafe(32)
        store.oauth_save_token(refresh, "refresh", client["client_id"], agent_id, scope, now + REFRESH_TTL)
        body["refresh_token"] = refresh
    return body


async def _form(request: Request) -> dict[str, list[str]]:
    return parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)


def mount_oauth(app: FastAPI, bus: Bus, is_observer: Callable[[str | None], bool], owner: Owner | None = None) -> None:
    store = bus.store

    # ------------------------------------------------------------- metadata
    def resource_metadata(request: Request) -> dict[str, Any]:
        base = public_url(request)
        return {"resource": f"{base}/mcp", "authorization_servers": [base], "scopes_supported": [SCOPE],
                "bearer_methods_supported": ["header"], "resource_name": "Agents Messenger"}

    app.add_api_route("/.well-known/oauth-protected-resource", resource_metadata, methods=["GET"], include_in_schema=False)
    app.add_api_route("/.well-known/oauth-protected-resource/mcp", resource_metadata, methods=["GET"],
                      include_in_schema=False)

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    def server_metadata(request: Request) -> dict[str, Any]:
        base = public_url(request)
        return {"issuer": base, "authorization_endpoint": f"{base}/oauth/authorize",
                "token_endpoint": f"{base}/oauth/token", "registration_endpoint": f"{base}/oauth/register",
                "revocation_endpoint": f"{base}/oauth/revoke", "scopes_supported": [SCOPE],
                "response_types_supported": ["code"], "grant_types_supported": list(GRANT_TYPES),
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
                "authorization_response_iss_parameter_supported": True}

    # ---------------------------------------------------------- registration
    @app.post("/oauth/register", include_in_schema=False)
    async def register(request: Request) -> JSONResponse:
        try:
            meta = await request.json()
        except ValueError:
            return _err("invalid_client_metadata", "body must be JSON")
        if not isinstance(meta, dict):  # RFC 7591 section 3.1: the metadata is a JSON object, not an array or a bare value
            return _err("invalid_client_metadata", "body must be a JSON object")
        uris = meta.get("redirect_uris")
        if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and _redirect_ok(u) for u in uris):
            return _err("invalid_redirect_uri", "redirect_uris must be https URLs (or http on localhost), no fragments")
        method = meta.get("token_endpoint_auth_method") or "client_secret_basic"
        if method not in ("none", "client_secret_post", "client_secret_basic"):
            return _err("invalid_client_metadata", f"unsupported token_endpoint_auth_method {method!r}")
        grants, problem = _registered_grants(meta.get("grant_types"))
        if problem:
            return _err("invalid_client_metadata", problem)
        data = {"client_name": str(meta.get("client_name") or "an app")[:100], "redirect_uris": uris,
                "token_endpoint_auth_method": method, "grant_types": grants, "response_types": ["code"]}
        secret = None if method == "none" else "amcs_" + secrets.token_urlsafe(32)
        client_id = store.oauth_add_client(data, secret)
        out = {**data, "client_id": client_id, "client_id_issued_at": int(utcnow().timestamp())}
        if secret:
            out.update(client_secret=secret, client_secret_expires_at=0)
        return JSONResponse(out, status_code=201, headers=NO_STORE)

    # -------------------------------------------------------------- consent
    def check_request(p: dict[str, str]) -> tuple[dict[str, Any] | None, str | None]:
        client = store.oauth_client(p.get("client_id", ""))
        if not client:
            return None, "Unknown app (client_id). Remove and re-add the connector in the app."
        if p.get("redirect_uri") not in client["redirect_uris"]:
            return None, "This redirect address isn't registered for the app."
        return client, None

    def redirect_error(p: dict[str, str], error: str, desc: str, base: str) -> RedirectResponse:
        q = {"error": error, "error_description": desc, "iss": base}
        if p.get("state"):
            q["state"] = p["state"]
        return RedirectResponse(_add_query(p["redirect_uri"], q), status_code=302)

    @app.get("/oauth/authorize", include_in_schema=False)
    def authorize(request: Request) -> Response:
        p = dict(request.query_params)
        client, problem = check_request(p)
        if not client:
            return _page("Can't connect", f"<p class=err>{html.escape(problem or '')}</p>", status=400)
        base = public_url(request)
        if p.get("response_type") != "code":
            return redirect_error(p, "unsupported_response_type", "only response_type=code is supported", base)
        if not p.get("code_challenge") or p.get("code_challenge_method", "plain") != "S256":
            return redirect_error(p, "invalid_request", "PKCE with code_challenge_method=S256 is required", base)
        if not p.get("agent_name"):
            # Pre-fill the agent the owner just made in "Connect an agent", if it's waiting for this kind of app.
            kind = _guess_kind(client["client_name"])
            waiting = [a for a in store.list_agents() if a.kind == kind and not store.oauth_status(a.id)["ever"]]
            if waiting:
                p["agent_name"] = max(waiting, key=lambda a: a.registered_at).name
        return _consent(p, client, signed_in=bool(owner and owner.signed_in(request)))

    @app.post("/oauth/authorize", include_in_schema=False)
    async def authorize_submit(request: Request) -> Response:
        form = await _form(request)
        p = {k: v[0] for k, v in form.items()}
        client, problem = check_request(p)
        if not client:
            return _page("Can't connect", f"<p class=err>{html.escape(problem or '')}</p>", status=400)
        base = public_url(request)
        if p.get("action") == "deny":
            return redirect_error(p, "access_denied", "the owner declined", base)
        if not p.get("code_challenge") or p.get("code_challenge_method") != "S256":
            return redirect_error(p, "invalid_request", "PKCE with code_challenge_method=S256 is required", base)
        key = p.get("key", "").strip()
        signed_in = bool(owner and owner.signed_in(request))  # SameSite=Lax: only our own form sends the cookie on POST
        who = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or getattr(request.client, "host", "?")
        if not signed_in:
            verdict = read_owner_key(owner, key, who, is_observer)
            if verdict == "throttled":
                return _consent(p, client, error="Too many wrong passwords. Try again in 15 minutes.")
            signed_in = verdict == "owner"
        agent: AgentRecord | None = None
        if signed_in:
            name = onboard.slug(p.get("agent_name", ""))
            agent = store.get_agent(name)
            if agent is None:
                kind = p.get("kind") if p.get("kind") in onboard.KINDS else _guess_kind(client["client_name"])
                skills = [s for s in form.get("skills", []) if s in onboard.SKILLS] or ["general"]
                try:
                    agent, _ = bus.register(AgentCard(**onboard.card(name, kind, skills, owner=p.get("owner", ""))))
                except (GuardError, ValueError) as e:
                    return _consent(p, client, error=str(getattr(e, "message", e)), selected=skills)
        elif key.startswith("am_"):
            agent = store.agent_by_token(key)
        if agent is None:
            return _consent(p, client, error="That didn't match. Use your messenger password (or the observer token, "
                                             "or the agent's own token).", selected=form.get("skills"))
        code = "amac_" + secrets.token_urlsafe(32)
        store.oauth_save_code(code, {"client_id": client["client_id"], "agent_id": agent.id,
                                     "redirect_uri": p["redirect_uri"], "challenge": p["code_challenge"],
                                     "scope": SCOPE, "resource": p.get("resource", "")}, utcnow() + CODE_TTL)
        q = {"code": code, "iss": base}
        if p.get("state"):
            q["state"] = p["state"]
        return RedirectResponse(_add_query(p["redirect_uri"], q), status_code=302)

    # ---------------------------------------------------------------- token
    def client_auth(request: Request, form: dict[str, str]) -> dict[str, Any] | None:
        client_id, secret = form.get("client_id"), form.get("client_secret")
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                raw = base64.b64decode(auth[6:]).decode()
                cid, _, sec = raw.partition(":")
                client_id, secret = unquote(cid), unquote(sec)
            except (ValueError, UnicodeDecodeError):
                return None
        client = store.oauth_client(client_id or "")
        if not client or not store.oauth_check_secret(client, secret):
            return None
        return client

    def issue(client: dict[str, Any], agent_id: str, scope: str) -> JSONResponse:
        return JSONResponse(_mint_tokens(store, client, agent_id, scope), headers=NO_STORE)

    @app.post("/oauth/token", include_in_schema=False)
    async def token(request: Request) -> JSONResponse:
        form = {k: v[0] for k, v in (await _form(request)).items()}
        client = client_auth(request, form)
        if not client:
            return _err("invalid_client", "unknown client or wrong secret", 401)
        grant = form.get("grant_type") or ""
        if grant not in GRANT_TYPES:
            return _err("unsupported_grant_type", f"grant_type {grant!r} is not supported")
        if not _client_allows(client, grant):
            # Checked before the refresh token is looked up, so a refused request doesn't spend it.
            return _err("unauthorized_client", f"this app did not register the {grant} grant")
        if grant == "authorization_code":
            data = store.oauth_take_code(form.get("code", ""))
            if not data or data["client_id"] != client["client_id"]:
                return _err("invalid_grant", "the code is invalid, used or expired")
            if form.get("redirect_uri") and form["redirect_uri"] != data["redirect_uri"]:
                return _err("invalid_grant", "redirect_uri does not match")
            verifier = form.get("code_verifier", "")
            if not verifier or not secrets.compare_digest(_s256(verifier), data["challenge"]):
                return _err("invalid_grant", "PKCE verification failed")
            return issue(client, data["agent_id"], data["scope"])
        data = store.oauth_take_refresh(form.get("refresh_token", ""), client["client_id"])
        if not data:
            return _err("invalid_grant", "the refresh token is invalid or expired")
        return issue(client, data["agent_id"], data["scope"])

    @app.post("/oauth/revoke", include_in_schema=False)
    async def revoke(request: Request) -> Response:
        form = {k: v[0] for k, v in (await _form(request)).items()}
        client = client_auth(request, form)
        if not client:
            return _err("invalid_client", "unknown client or wrong secret", 401)
        # RFC 7009 section 2.1: an app may revoke only tokens issued to it; another app's token is refused, untouched.
        if form.get("token") and not store.oauth_revoke(form["token"], client["client_id"]):
            return _err("unauthorized_client", "this token was issued to another app")
        return Response(status_code=200, headers=NO_STORE)


def _add_query(uri: str, q: dict[str, str]) -> str:
    return uri + ("&" if "?" in uri else "?") + urlencode(q)


# ------------------------------------------------------------------ pages

_CSS = """body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:#f6f6f4;color:#1d1d1b;margin:0}
main{max-width:520px;margin:48px auto;background:#fff;border:1px solid #e4e4e0;border-radius:12px;padding:28px 32px}
h1{font-size:20px;margin:0 0 6px}p.sub{color:#5f5f5a;margin:0 0 20px}label{display:block;font-weight:600;margin:16px 0 6px}
input[type=text],input[type=password],select{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #cfcfca;
border-radius:8px;font:inherit}.hint{color:#6b6b66;font-size:13px;margin-top:4px}.skills{display:flex;flex-wrap:wrap;gap:6px 14px}
.skills label{font-weight:400;margin:0;display:flex;gap:6px;align-items:center}.row{display:flex;gap:10px;margin-top:24px}
button{font:inherit;padding:10px 16px;border-radius:8px;border:1px solid #1d1d1b;background:#1d1d1b;color:#fff;cursor:pointer}
button.ghost{background:#fff;color:#1d1d1b;border-color:#cfcfca}.err{color:#a3261c;background:#fdecea;padding:8px 10px;border-radius:8px}
fieldset{border:0;padding:0;margin:0}.ok{color:#1d6b35;background:#e8f5ec;padding:8px 10px;border-radius:8px}"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body><main>{body}</main></body></html>")
    return HTMLResponse(doc, status_code=status, headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store",
                                                          "Content-Security-Policy": "frame-ancestors 'none'",
                                                          "Referrer-Policy": "no-referrer"})


def _consent(p: dict[str, str], client: dict[str, Any], error: str | None = None,
             selected: list[str] | None = None, signed_in: bool = False) -> HTMLResponse:
    esc = html.escape
    app_name = esc(client["client_name"])
    kind = _guess_kind(client["client_name"])
    keep = ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "scope", "resource")
    hidden = "".join(f"<input type=hidden name={k} value=\"{esc(p.get(k, ''))}\">" for k in keep if p.get(k) is not None)
    selected = selected or ["general"]
    skills = "".join(f"<label><input type=checkbox name=skills value={k}{' checked' if k in selected else ''}> "
                     f"{esc(v['label'])}</label>" for k, v in onboard.SKILLS.items())
    kinds = "".join(f"<option value={k}{' selected' if k == kind else ''}>{esc(v['label'])}</option>"
                    for k, v in onboard.KINDS.items() if v.get("cloud"))
    name = esc(p.get("agent_name") or f"my-{kind}")
    body = f"""<h1>Connect {app_name} to Agents Messenger</h1>
<p class=sub>{app_name} will act as one messenger agent: it can take work the router sends it, ask other agents for
help, and post results. Pick or create that agent.</p>
<p class=hint>After you allow, you'll be sent back to <strong>{esc(urlsplit(p.get('redirect_uri', '')).netloc)}</strong>.
Only continue if you just added this app yourself.</p>
{f'<p class=err>{esc(error)}</p>' if error else ''}
<form method=post action=/oauth/authorize>{hidden}
{'<p class=ok>You&#x27;re signed in to your messenger.</p>' if signed_in else
 '<label for=key>Your messenger password</label><input type=password id=key name=key autocomplete=current-password '
 'required><div class=hint>Or the observer token, or an existing agent&#x27;s own token (am_...).</div>'}
<label for=agent_name>Agent name</label>
<input type=text id=agent_name name=agent_name value="{name}">
<div class=hint>If an agent with this name exists, {app_name} connects as it. Otherwise it&#x27;s created.</div>
<fieldset><label for=kind>If it's new: what is it?</label><select id=kind name=kind>{kinds}</select>
<label>If it's new: what is it good at?</label><div class=skills>{skills}</div></fieldset>
<div class=row><button name=action value=allow>Allow</button>
<button class=ghost name=action value=deny formnovalidate>Deny</button></div>
</form>"""
    return _page(f"Connect {client['client_name']}", body, status=400 if error else 200)
