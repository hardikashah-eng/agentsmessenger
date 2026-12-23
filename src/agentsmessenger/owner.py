"""The owner's sign-in: a password instead of a token to copy around.

First visit: the home page asks the owner to pick a password. That's allowed only
in the first 30 minutes after the server starts (restart it to reopen the window),
or with the observer token or AMSG_SETUP_CODE, so a stranger who finds a fresh
deployment can't claim it later.

After that the owner signs in with the password and gets a session cookie
(HttpOnly, SameSite=Lax, Secure on HTTPS). The cookie works anywhere the observer
token does. Requests that change something and rely on the cookie must also send
the header `X-AMSG: 1`; other sites can't add that header, so they can't act for
the owner. The observer token still works for scripts and the CLI.

Changing the password needs the current one, so a copied cookie alone can't take
the account over. Signing out (with the header) and changing the password both
sign every browser out, so a copied cookie stops working then too.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .store import Store

COOKIE = "amsg_session"
SESSION_DAYS = 30
CLAIM_WINDOW_S = 30 * 60
FAIL_WINDOW_S = 15 * 60
MAX_FAILS_PER_ADDRESS = 10
# The address is read from X-Forwarded-For, which any caller can set, so a per-address limit alone
# can be dodged by sending a new address with every guess. This cap counts every address together.
MAX_FAILS_OVERALL = 50
CSRF_HEADER = "x-amsg"


class PasswordBody(BaseModel):
    password: str = Field(min_length=8, max_length=200)
    setup_code: str | None = None


class LoginBody(BaseModel):
    password: str = Field(max_length=200)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(max_length=200)
    password: str = Field(min_length=8, max_length=200)


SESSION_EPOCH = "owner_session_epoch"  # setting mixed into the cookie key; a new value signs every owner cookie out


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def same_secret(given: str | None, expected: str | None) -> bool:
    """Constant-time comparison that answers False, not TypeError, when either side has non-ASCII
    characters (hmac.compare_digest refuses such str); headers, cookies and query strings can carry them."""
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class Owner:
    """Password, session cookies and the observer token, kept in the store's settings."""

    def __init__(self, store: Store, observer_token: str | None = None) -> None:
        self.store = store
        self.started = time.monotonic()
        self._fails: dict[str, list[float]] = {}
        self._all_fails: list[float] = []
        self._lock = threading.Lock()
        saved = store.get_setting("observer_token")
        self.observer_token = observer_token or saved or ("obs_" + secrets.token_urlsafe(24))
        if self.observer_token != saved:
            store.set_setting("observer_token", self.observer_token)
        if not store.get_setting("session_secret"):
            store.set_setting("session_secret", secrets.token_urlsafe(32))

    # ------------------------------------------------------------- password
    @property
    def has_password(self) -> bool:
        return bool(self.store.get_setting("owner_password"))

    def claim_open(self) -> bool:
        return not self.has_password and time.monotonic() - self.started < CLAIM_WINDOW_S

    def can_set_up(self, code: str | None) -> bool:
        if self.has_password:
            return False
        env = os.environ.get("AMSG_SETUP_CODE")
        if same_secret(code, self.observer_token) or same_secret(code, env):
            return True
        return self.claim_open()

    def set_password(self, password: str) -> None:
        salt = secrets.token_bytes(16)
        self.store.set_setting("owner_password", base64.b64encode(salt + _scrypt(password, salt)).decode())
        self.store.set_setting("session_secret", secrets.token_urlsafe(32))  # signs everyone else out

    def change_password(self, current: str, new: str) -> bool:
        """Set a new password only when `current` is the password now; False (nothing changed) otherwise."""
        if not self.check_password(current):
            return False
        self.set_password(new)
        return True

    def check_password(self, password: str) -> bool:
        raw = self.store.get_setting("owner_password")
        if not raw or not password:
            return False
        blob = base64.b64decode(raw)
        return hmac.compare_digest(_scrypt(password, blob[:16]), blob[16:])

    def throttled(self, who: str) -> bool:
        """At most 10 wrong passwords per 15 minutes from one address, and 50 from all addresses together."""
        now = time.monotonic()
        with self._lock:
            self._forget_old_fails(now)
            return len(self._fails.get(who, [])) >= MAX_FAILS_PER_ADDRESS or len(self._all_fails) >= MAX_FAILS_OVERALL

    def failed(self, who: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._fails.setdefault(who, []).append(now)
            self._all_fails.append(now)

    def _forget_old_fails(self, now: float) -> None:
        """Drop failures older than the window, and addresses with none left, so made-up addresses don't pile up."""
        cutoff = now - FAIL_WINDOW_S
        self._all_fails = [t for t in self._all_fails if t > cutoff]
        for who in list(self._fails):
            recent = [t for t in self._fails[who] if t > cutoff]
            if recent:
                self._fails[who] = recent
            else:
                del self._fails[who]

    # ------------------------------------------------------------- sessions
    def _sign(self, payload: str) -> str:
        # The epoch is empty until the first sign-out, so cookies issued before it existed stay valid.
        key = ((self.store.get_setting("session_secret") or "") + (self.store.get_setting(SESSION_EPOCH) or "")).encode()
        return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()

    def sign_out_everywhere(self) -> None:
        """Make every owner cookie issued so far invalid, and nothing else signed with the session secret."""
        self.store.set_setting(SESSION_EPOCH, secrets.token_urlsafe(16))

    def new_session(self) -> str:
        exp = str(int(time.time()) + SESSION_DAYS * 86400)
        return f"{exp}.{self._sign(exp)}"

    def valid_session(self, value: str | None) -> bool:
        if not value or "." not in value:
            return False
        exp, sig = value.split(".", 1)
        return exp.isdigit() and int(exp) > time.time() and same_secret(sig, self._sign(exp))

    def signed_in(self, request: Request) -> bool:
        return self.valid_session(request.cookies.get(COOKIE))

    def is_owner_request(self, request: Request) -> bool:
        """Signed in, and, if the request changes something, sent by our own pages."""
        if not self.signed_in(request):
            return False
        return request.method in ("GET", "HEAD", "OPTIONS") or request.headers.get(CSRF_HEADER) == "1"


def _set_cookie(resp: JSONResponse, request: Request, value: str) -> JSONResponse:
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(COOKIE, value, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=https, path="/")
    return resp


def mount_owner(app: FastAPI, owner: Owner) -> None:
    def client_ip(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")

    @app.get("/v1/session", include_in_schema=False)
    def session(request: Request) -> dict[str, Any]:
        return {"signed_in": owner.signed_in(request), "setup_needed": not owner.has_password,
                "claim_open": owner.claim_open()}

    @app.post("/v1/session/setup", include_in_schema=False)
    def setup(body: PasswordBody, request: Request) -> JSONResponse:
        if owner.has_password:
            raise HTTPException(409, "already set up; sign in instead")
        if not owner.can_set_up(body.setup_code):
            raise HTTPException(403, "The 30-minute setup window has passed. Restart the server to reopen it, or "
                                     "enter the observer token or AMSG_SETUP_CODE as the setup code.")
        owner.set_password(body.password)
        return _set_cookie(JSONResponse({"signed_in": True}), request, owner.new_session())

    @app.post("/v1/session/login", include_in_schema=False)
    def login(body: LoginBody, request: Request) -> JSONResponse:
        who = client_ip(request)
        if owner.throttled(who):
            raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
        if not owner.check_password(body.password):
            owner.failed(who)
            raise HTTPException(401, "That password didn't match.")
        return _set_cookie(JSONResponse({"signed_in": True}), request, owner.new_session())

    @app.post("/v1/session/logout", include_in_schema=False)
    def logout(request: Request) -> JSONResponse:
        # Only the owner's own pages (cookie plus header) may end every session; anyone may clear their own cookie.
        if owner.is_owner_request(request):
            owner.sign_out_everywhere()
        resp = JSONResponse({"signed_in": False})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.post("/v1/session/password", include_in_schema=False)
    def change_password(body: ChangePasswordBody, request: Request) -> JSONResponse:
        if not owner.is_owner_request(request):
            raise HTTPException(401, "sign in first")
        who = client_ip(request)
        if owner.throttled(who):
            raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
        if not owner.change_password(body.current_password, body.password):
            owner.failed(who)
            raise HTTPException(403, "Your current password didn't match.")
        return _set_cookie(JSONResponse({"ok": True}), request, owner.new_session())

    @app.get("/v1/session/api-key", include_in_schema=False)
    def api_key(request: Request) -> dict[str, str]:
        """The observer token, for scripts, `amsg add` and the advanced view."""
        if not owner.signed_in(request):
            raise HTTPException(401, "sign in first")
        return {"observer_token": owner.observer_token}
