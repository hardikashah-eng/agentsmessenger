"""Company sign-in (OpenID Connect) for the people around the owner, with viewer, approver and admin roles.

The owner's password (owner.py) is one person's key. A small team needs more: a teammate who watches the
work, one who approves results, one who runs the place, each signing in with the company account they
already have (Okta, Google Workspace, Microsoft Entra ID, Keycloak, ... any OpenID provider).

Off unless both AMSG_OIDC_ISSUER and AMSG_OIDC_CLIENT_ID are set. Then:

- The home page shows "Sign in with your company account". /v1/oidc/login sends the browser to the
  provider (authorization code flow, PKCE S256, state bound to a browser cookie, nonce); /v1/oidc/callback
  swaps the code for an ID token, checks it (signature with the provider's published keys, issuer,
  audience, expiry, nonce) and sets a session cookie.
- Who gets which role is set in the environment; anyone who matches no rule is refused:
    AMSG_OIDC_ADMINS="alice@acme.com"   AMSG_OIDC_APPROVERS="group:eng-leads"   AMSG_OIDC_VIEWERS="@acme.com"
  An entry is an e-mail address, "@domain" (any verified address there) or "group:<name>" (from the ID
  token's groups claim, AMSG_OIDC_GROUPS_CLAIM, "groups" by default). The highest matching role wins.
  E-mail rules count only when the provider says the address is verified. The role is worked out again on
  every request from the current settings, so taking someone off a list takes effect at the next restart.
- viewer: reads everything the owner sees, except the notification settings and outbox (they hold the owner's
  e-mail address). approver: also approves or rejects results, signs off, answers agents in a thread and
  pauses a thread. admin: everything the owner's sign-in can do, except
  showing the observer token, changing the password and connecting apps over OAuth, which stay the owner's.
  Anything not listed as a viewer or approver action needs admin, so a new route is admin-only by default.
- Requests that change something and rely on the cookie must send `X-AMSG: 1`, as for the owner's cookie.

AMSG_OIDC_CLIENT_SECRET is optional (a public client with PKCE alone, if the provider allows it).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .oauth import public_url

log = logging.getLogger("agentsmessenger.oidc")

COOKIE = "amsg_member"
FLOW_COOKIE = "amsg_oidc_flow"
CSRF_HEADER = "x-amsg"
ROLES = ("viewer", "approver", "admin")
FLOW_TTL_S = 600  # a sign-in has 10 minutes to come back from the provider
LEEWAY_S = 60  # clock difference allowed between us and the provider
CACHE_TTL_S = 3600  # discovery document and signing keys
KEY_REFRESH_GAP_S = 60  # an unknown key id fetches the keys again at most once a minute
MAX_FLOWS = 1000
SIGNING_ALGS = ("RS256", "ES256")

# POSTs an approver may make: decisions on work that's already running. Everything else that changes
# something (new tasks, agents, caps, schedules, settings, deletes) needs admin.
APPROVER_ACTIONS = re.compile(r"^/v1/observe/threads/[^/]+/(verdict|signoff|messages|pause)$")
# Reads kept for admins: the notification settings and the outbox, which both hold the address the owner's
# "waiting on you" emails go to (the outbox in each message's `to` and its To: header).
ADMIN_READS = frozenset({"/v1/observe/notifications/settings", "/v1/observe/notifications/outbox"})


class OIDCError(Exception):
    """A sign-in that can't go on; the message is safe to show the person signing in."""


def _b64url_decode(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise OIDCError("malformed token")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except binascii.Error as exc:  # e.g. 4n+1 characters; a bare ValueError here would end the callback in a 500
        raise OIDCError("malformed token") from exc


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int(text: str) -> int:
    return int.from_bytes(_b64url_decode(text), "big")


def pkce_challenge(verifier: str) -> str:
    """RFC 7636 S256: BASE64URL(SHA256(ASCII(code_verifier)))."""
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def _local(host: str | None) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _https_or_local(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    u = urlsplit(url)
    return bool(u.netloc) and (u.scheme == "https" or (u.scheme == "http" and _local(u.hostname)))


# ------------------------------------------------------------------ settings
def _entries(raw: str | None) -> tuple[str, ...]:
    return tuple(e.strip().lower() for e in (raw or "").split(",") if e.strip())


@dataclass(frozen=True)
class OIDCConfig:
    issuer: str
    client_id: str
    client_secret: str | None = None
    scopes: str = "openid email profile"
    groups_claim: str = "groups"
    admins: tuple[str, ...] = ()
    approvers: tuple[str, ...] = ()
    viewers: tuple[str, ...] = ()
    session_hours: float = 12.0
    algs: tuple[str, ...] = SIGNING_ALGS

    @classmethod
    def from_env(cls) -> "OIDCConfig | None":
        issuer = os.environ.get("AMSG_OIDC_ISSUER", "").strip()
        client_id = os.environ.get("AMSG_OIDC_CLIENT_ID", "").strip()
        if not issuer or not client_id:
            return None
        try:
            hours = float(os.environ.get("AMSG_OIDC_SESSION_HOURS", "12"))
        except ValueError:
            hours = 12.0
        return cls(issuer=issuer, client_id=client_id,
                   client_secret=os.environ.get("AMSG_OIDC_CLIENT_SECRET", "").strip() or None,
                   scopes=os.environ.get("AMSG_OIDC_SCOPES", "").strip() or "openid email profile",
                   groups_claim=os.environ.get("AMSG_OIDC_GROUPS_CLAIM", "").strip() or "groups",
                   admins=_entries(os.environ.get("AMSG_OIDC_ADMINS")),
                   approvers=_entries(os.environ.get("AMSG_OIDC_APPROVERS")),
                   viewers=_entries(os.environ.get("AMSG_OIDC_VIEWERS")),
                   session_hours=min(max(hours, 0.25), 24 * 7))

    def rule_groups(self) -> set[str]:
        return {e[len("group:"):] for e in self.admins + self.approvers + self.viewers if e.startswith("group:")}


def _matches(entry: str, email: str | None, groups: set[str]) -> bool:
    if entry.startswith("group:"):
        return entry[len("group:"):] in groups
    if not email:
        return False
    if entry.startswith("@"):
        return email.endswith(entry)
    return email == entry


def role_for(cfg: OIDCConfig, email: str | None, groups: set[str]) -> str | None:
    """The highest role whose rules match this person, or None (refused)."""
    email = email.lower() if email else None
    groups = {g.lower() for g in groups}
    for role, rules in (("admin", cfg.admins), ("approver", cfg.approvers), ("viewer", cfg.viewers)):
        if any(_matches(e, email, groups) for e in rules):
            return role
    return None


def required_role(method: str, path: str) -> str:
    """The least role that may make this request with a member's cookie."""
    if method in ("GET", "HEAD", "OPTIONS"):
        return "admin" if path in ADMIN_READS else "viewer"
    if method == "POST" and APPROVER_ACTIONS.match(path):
        return "approver"
    return "admin"


def role_at_least(role: str | None, needed: str) -> bool:
    return role in ROLES and ROLES.index(role) >= ROLES.index(needed)


# ------------------------------------------------------------------ discovery
def validate_discovery(doc: Any, issuer: str) -> dict[str, Any]:
    """OpenID Connect Discovery 1.0: the issuer must be identical, the endpoints present and on https."""
    if not isinstance(doc, dict):
        raise OIDCError("the provider's configuration isn't a JSON object")
    if doc.get("issuer") != issuer:
        raise OIDCError("the provider's configuration names a different issuer than AMSG_OIDC_ISSUER")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not _https_or_local(doc.get(key)):
            raise OIDCError(f"the provider's configuration has no https {key}")
    return doc


def discovery_url(issuer: str) -> str:
    return issuer.rstrip("/") + "/.well-known/openid-configuration"


# ------------------------------------------------------------------ ID tokens
def _rsa_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    key = rsa.RSAPublicNumbers(_int(jwk["e"]), _int(jwk["n"])).public_key()
    if key.key_size < 2048:
        raise OIDCError("the provider's RSA key is shorter than 2048 bits")
    return key


def _ec_key(jwk: dict[str, Any]) -> ec.EllipticCurvePublicKey:
    x, y = _b64url_decode(jwk["x"]), _b64url_decode(jwk["y"])
    if jwk.get("crv") != "P-256" or len(x) != 32 or len(y) != 32:
        raise OIDCError("unsupported EC key")
    return ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()


def _verify_one(alg: str, jwk: dict[str, Any], signing_input: bytes, sig: bytes) -> bool:
    try:
        if alg == "RS256":
            _rsa_key(jwk).verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
        elif alg == "ES256":
            if len(sig) != 64:  # RFC 7518 3.4: R and S, 32 octets each
                return False
            der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
            _ec_key(jwk).verify(der, signing_input, ec.ECDSA(hashes.SHA256()))
        else:
            return False
    except (InvalidSignature, OIDCError, KeyError, ValueError, TypeError):
        return False
    return True


class UnknownKey(OIDCError):
    """No published key fits the token; the keys may have rotated."""


def verify_jws(token: str, jwks: dict[str, Any], algs: tuple[str, ...] = SIGNING_ALGS) -> dict[str, Any]:
    """Check a compact JWS signature against a JWK Set and return its claims. Never accepts `none` or HMAC."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        raise OIDCError("malformed token")
    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except (ValueError, UnicodeDecodeError) as exc:
        raise OIDCError("malformed token") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise OIDCError("malformed token")
    alg = header.get("alg")
    if alg not in algs:
        raise OIDCError(f"token signed with an algorithm this messenger doesn't accept ({alg})")
    if "crit" in header:
        raise OIDCError("token uses header extensions this messenger doesn't understand")
    kty = "RSA" if alg.startswith("RS") else "EC"
    keys = [k for k in (jwks.get("keys") or []) if isinstance(k, dict) and k.get("kty") == kty
            and k.get("use", "sig") == "sig" and k.get("alg") in (None, alg)]
    if header.get("kid") is not None:
        keys = [k for k in keys if k.get("kid") == header["kid"]]
    if not keys:
        raise UnknownKey("no published signing key matches the token")
    signing_input, sig = f"{parts[0]}.{parts[1]}".encode("ascii"), _b64url_decode(parts[2])
    if not any(_verify_one(alg, k, signing_input, sig) for k in keys[:5]):
        raise OIDCError("the token's signature doesn't verify")
    return claims


def _same(given: str, expected: str) -> bool:
    """Constant-time equality that refuses, rather than raising TypeError, when either side has non-ASCII characters.

    hmac.compare_digest rejects str with non-ASCII characters, and a cookie (read as Latin-1) or a token claim can carry them;
    comparing the UTF-8 bytes keeps the check constant-time and turns such a value into a plain mismatch. surrogatepass
    keeps a lone surrogate (a JSON "\\ud800" escape in a claim) from raising UnicodeEncodeError instead.
    """
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass"))


def validate_claims(claims: dict[str, Any], cfg: OIDCConfig, nonce: str, now: float | None = None,
                    max_age_s: float = FLOW_TTL_S) -> dict[str, Any]:
    """OpenID Connect Core 1.0, 3.1.3.7: issuer, audience, authorized party, expiry, issue time, nonce."""
    now = time.time() if now is None else now
    if claims.get("iss") != cfg.issuer:
        raise OIDCError("the token is from a different issuer")
    aud = claims.get("aud")
    auds = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
    if cfg.client_id not in auds:
        raise OIDCError("the token isn't meant for this messenger")
    if len(auds) > 1:  # other audiences aren't trusted (3.1.3.7 step 3)
        raise OIDCError("the token is also meant for other applications")
    if "azp" in claims and claims["azp"] != cfg.client_id:
        raise OIDCError("the token was issued to a different application")
    exp, iat = claims.get("exp"), claims.get("iat")
    if not isinstance(exp, (int, float)) or now >= exp + LEEWAY_S:
        raise OIDCError("the token has expired")
    if not isinstance(iat, (int, float)) or iat > now + LEEWAY_S or iat < now - max_age_s - LEEWAY_S:
        raise OIDCError("the token was issued at an unexpected time")
    if not isinstance(claims.get("nonce"), str) or not _same(claims["nonce"], nonce):
        raise OIDCError("the token doesn't belong to this sign-in")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise OIDCError("the token names no user")
    return claims


def identity(claims: dict[str, Any], cfg: OIDCConfig) -> dict[str, Any]:
    """What the session keeps: the subject, the e-mail if verified, and only the groups the rules mention."""
    verified = claims.get("email_verified") in (True, "true")
    email = claims.get("email") if verified and isinstance(claims.get("email"), str) else None
    raw = claims.get(cfg.groups_claim)
    groups = {g.lower() for g in raw if isinstance(g, str)} if isinstance(raw, list) else set()
    return {"sub": claims["sub"], "email": email.lower() if email else None,
            "name": claims.get("name") if isinstance(claims.get("name"), str) else None,
            "groups": sorted(groups & cfg.rule_groups())}


# ------------------------------------------------------------------ provider
class HttpJson:
    """The two calls a sign-in makes; tests swap in a fake."""

    def get_json(self, url: str) -> Any:
        r = httpx.get(url, timeout=10, follow_redirects=False, headers={"Accept": "application/json"})
        r.raise_for_status()
        return r.json()

    def post_form(self, url: str, data: dict[str, str], headers: dict[str, str]) -> Any:
        r = httpx.post(url, data=data, timeout=10, follow_redirects=False, headers={"Accept": "application/json", **headers})
        r.raise_for_status()
        return r.json()


@dataclass
class Provider:
    cfg: OIDCConfig
    http: Any = field(default_factory=HttpJson)
    clock: Callable[[], float] = time.monotonic
    _doc: tuple[float, dict[str, Any]] | None = field(default=None, repr=False)
    _jwks: tuple[float, dict[str, Any]] | None = field(default=None, repr=False)

    def config(self) -> dict[str, Any]:
        cached = self._doc
        if cached is None or self.clock() - cached[0] > CACHE_TTL_S:
            try:
                doc = self.http.get_json(discovery_url(self.cfg.issuer))
            except (httpx.HTTPError, ValueError) as exc:
                raise OIDCError("couldn't reach the sign-in provider") from exc
            cached = self._doc = (self.clock(), validate_discovery(doc, self.cfg.issuer))
        return cached[1]

    def jwks(self, refresh: bool = False) -> dict[str, Any]:
        cached = self._jwks
        age = None if cached is None else self.clock() - cached[0]
        if cached is None or age is None or age > CACHE_TTL_S or (refresh and age > KEY_REFRESH_GAP_S):
            try:
                keys = self.http.get_json(self.config()["jwks_uri"])
            except (httpx.HTTPError, ValueError) as exc:
                raise OIDCError("couldn't fetch the sign-in provider's keys") from exc
            if not isinstance(keys, dict) or not isinstance(keys.get("keys"), list):
                raise OIDCError("the sign-in provider's keys aren't a JWK Set")
            cached = self._jwks = (self.clock(), keys)
        return cached[1]

    def authorize_url(self, redirect_uri: str, state: str, nonce: str, verifier: str) -> str:
        endpoint = self.config()["authorization_endpoint"]
        query = urlencode({"response_type": "code", "client_id": self.cfg.client_id, "redirect_uri": redirect_uri,
                           "scope": self.cfg.scopes, "state": state, "nonce": nonce,
                           "code_challenge": pkce_challenge(verifier), "code_challenge_method": "S256"})
        return endpoint + ("&" if "?" in endpoint else "?") + query

    def exchange(self, code: str, redirect_uri: str, verifier: str) -> str:
        """The code for an ID token at the token endpoint; returns the raw ID token."""
        doc = self.config()
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier}
        headers: dict[str, str] = {}
        methods = doc.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if self.cfg.client_secret and "client_secret_basic" in methods:
            # RFC 6749 2.3.1: both parts form-encoded, then HTTP Basic.
            pair = f"{quote(self.cfg.client_id, safe='')}:{quote(self.cfg.client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            data["client_id"] = self.cfg.client_id
            if self.cfg.client_secret:
                data["client_secret"] = self.cfg.client_secret
        try:
            out = self.http.post_form(doc["token_endpoint"], data, headers)
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError("the sign-in provider refused the sign-in code") from exc
        token = out.get("id_token") if isinstance(out, dict) else None
        if not isinstance(token, str):
            raise OIDCError("the sign-in provider sent no ID token (is 'openid' in AMSG_OIDC_SCOPES?)")
        return token

    def check_id_token(self, token: str, nonce: str) -> dict[str, Any]:
        try:
            claims = verify_jws(token, self.jwks(), self.cfg.algs)
        except UnknownKey:
            claims = verify_jws(token, self.jwks(refresh=True), self.cfg.algs)  # the provider may have rotated keys
        return validate_claims(claims, self.cfg, nonce)


# ------------------------------------------------------------------ sessions
class Flows:
    """Sign-ins under way: state -> nonce, PKCE verifier and a hash of the browser's flow cookie."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[float, str, str, str]] = {}
        self._lock = threading.Lock()

    def start(self, binding: str) -> tuple[str, str, str]:
        state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        now = time.monotonic()
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if now - v[0] < FLOW_TTL_S}
            if len(self._items) >= MAX_FLOWS:
                raise OIDCError("too many sign-ins under way; try again in a few minutes")
            self._items[state] = (now, nonce, verifier, hashlib.sha256(binding.encode()).hexdigest())
        return state, nonce, verifier

    def finish(self, state: str, binding: str | None) -> tuple[str, str]:
        with self._lock:
            item = self._items.pop(state, None)  # one use only
        if item is None or time.monotonic() - item[0] >= FLOW_TTL_S:
            raise OIDCError("this sign-in link is unknown, used or expired; start again")
        if not binding or not hmac.compare_digest(hashlib.sha256(binding.encode()).hexdigest(), item[3]):
            raise OIDCError("this sign-in was started in another browser; start again")
        return item[1], item[2]


class Members:
    """Company sign-in sessions and the role check the observer routes ask."""

    def __init__(self, secret: Callable[[], str], cfg: OIDCConfig | None = None, provider: Provider | None = None) -> None:
        self.cfg = cfg
        self.provider = provider or (Provider(cfg) if cfg else None)
        self._secret = secret
        self.flows = Flows()

    @property
    def enabled(self) -> bool:
        return self.cfg is not None

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret().encode(), ("member." + payload).encode(), hashlib.sha256).hexdigest()

    def new_session(self, ident: dict[str, Any], now: float | None = None) -> str:
        hours = self.cfg.session_hours if self.cfg else 0.0
        exp = int((time.time() if now is None else now) + hours * 3600)
        payload = _b64url(json.dumps({**ident, "exp": exp}, separators=(",", ":")).encode())
        return f"{payload}.{self._sign(payload)}"

    def session(self, value: str | None, now: float | None = None) -> dict[str, Any] | None:
        """The signed-in member and their current role, or None."""
        if not self.cfg or not value or value.count(".") != 1:
            return None
        payload, sig = value.split(".")
        if not _same(sig, self._sign(payload)):
            return None
        try:
            ident = json.loads(_b64url_decode(payload))
        except (OIDCError, ValueError, UnicodeDecodeError):
            return None
        if not isinstance(ident, dict) or not isinstance(ident.get("exp"), int):
            return None
        if ident["exp"] <= (time.time() if now is None else now):
            return None
        role = role_for(self.cfg, ident.get("email"), set(ident.get("groups") or []))
        return {**ident, "role": role} if role else None

    def allows(self, request: Request) -> bool:
        """True when a signed-in member may make this request. Raises 403 when they're signed in but their role is too low."""
        member = self.session(request.cookies.get(COOKIE))
        if member is None:
            return False
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != "1":
            return False
        needed = required_role(request.method, request.url.path)
        if not role_at_least(member["role"], needed):
            raise HTTPException(403, f"Your role ({member['role']}) can't do this; it needs {needed}. Ask an admin.")
        if needed != "viewer":
            log.info("member %s (%s) %s %s", member.get("email") or member["sub"], member["role"], request.method, request.url.path)
        return True


def _https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def mount_oidc(app: FastAPI, owner: Any, cfg: OIDCConfig | None = None) -> Members:
    """Routes under /v1/oidc. Returns the Members the observer routes consult (disabled when not configured)."""
    cfg = cfg or OIDCConfig.from_env()
    members = Members(lambda: owner.store.get_setting("session_secret") or "", cfg)

    def callback_url(request: Request) -> str:
        return f"{public_url(request)}/v1/oidc/callback"

    def refuse(message: str, status: int = 400) -> JSONResponse:
        resp = JSONResponse({"error": "sign_in_failed", "detail": message}, status_code=status, headers={"Cache-Control": "no-store"})
        resp.delete_cookie(FLOW_COOKIE, path="/v1/oidc")
        return resp

    @app.get("/v1/oidc/status", include_in_schema=False)
    def oidc_status(request: Request) -> dict[str, Any]:
        member = members.session(request.cookies.get(COOKIE))
        return {"enabled": members.enabled, "login_url": "/v1/oidc/login" if members.enabled else None,
                "signed_in": member is not None, "role": member["role"] if member else None,
                "email": member.get("email") if member else None, "name": member.get("name") if member else None}

    @app.get("/v1/oidc/login", include_in_schema=False)
    def oidc_login(request: Request) -> Any:
        if not members.enabled or members.provider is None:
            raise HTTPException(404, "company sign-in isn't set up (AMSG_OIDC_ISSUER, AMSG_OIDC_CLIENT_ID)")
        binding = secrets.token_urlsafe(24)
        try:
            state, nonce, verifier = members.flows.start(binding)
            url = members.provider.authorize_url(callback_url(request), state, nonce, verifier)
        except OIDCError as exc:
            return refuse(str(exc), 503)
        resp = RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})
        resp.set_cookie(FLOW_COOKIE, binding, max_age=FLOW_TTL_S, httponly=True, samesite="lax", secure=_https(request),
                        path="/v1/oidc")
        return resp

    @app.get("/v1/oidc/callback", include_in_schema=False)
    def oidc_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None) -> Any:
        conf, provider = members.cfg, members.provider
        if conf is None or provider is None:
            raise HTTPException(404, "company sign-in isn't set up")
        if error or not code or not state:
            return refuse("The sign-in was cancelled or refused by your company's sign-in page. Start again from the home page.")
        try:
            nonce, verifier = members.flows.finish(state, request.cookies.get(FLOW_COOKIE))
            claims = provider.check_id_token(provider.exchange(code, callback_url(request), verifier), nonce)
        except OIDCError as exc:
            log.warning("company sign-in failed: %s", exc)
            return refuse(f"Sign-in failed: {exc}.")
        ident = identity(claims, conf)
        if role_for(conf, ident["email"], set(ident["groups"])) is None:
            log.warning("company sign-in refused for %s: no role", ident["email"] or ident["sub"])
            return refuse("You signed in, but this messenger gives your account no role. Ask the owner to add you.", 403)
        resp = RedirectResponse("/", status_code=302, headers={"Cache-Control": "no-store"})
        resp.delete_cookie(FLOW_COOKIE, path="/v1/oidc")
        resp.set_cookie(COOKIE, members.new_session(ident), max_age=int(conf.session_hours * 3600),
                        httponly=True, samesite="lax", secure=_https(request), path="/")
        return resp

    @app.post("/v1/oidc/logout", include_in_schema=False)
    def oidc_logout() -> JSONResponse:
        resp = JSONResponse({"signed_in": False})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    return members
