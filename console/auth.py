"""Authentication and route policy for the Ops Console."""
import asyncio
from collections import Counter as Tally
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import json
import logging
from pathlib import Path
import re
from secrets import token_urlsafe
from time import monotonic, time
from uuid import uuid4

from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest

from audit.trail import AuditTrail, where
from gateway.auth import bearer, match_credential, timestamp
from console.sso import PENDING_SECONDS, Sso
from gateway.oidc import OidcError, looks_like_jwt, person

REQUEST = ContextVar("console_request")  # The request that this task serves, for the audit log.
ROLES = ("viewer", "operator", "admin")
REASONS = ("missing", "invalid", "role", "tenant", "csrf")
COOKIE = "__Host-console_session"
SSO_COOKIE = "__Host-console_sso"
SESSION_SECONDS = 3600
MAX_SESSIONS = 1024
READ_METHODS = {"GET", "HEAD"}
OPERATOR_ROUTES = {"whatif", "blame", "studio", "studio_compare", "studio_propose"}
OPERATOR_WRITES = {"studio_propose"}  # Everything else that changes something needs an admin.
TENANT_ROUTES = {"index", "static", "state", "curves", "whatif"}
SSO_DONE = '<!doctype html><meta http-equiv="refresh" content="0;url=/"><title>Signed in</title><a href="/">Continue</a>'
SSO_FAILED = {status: f'<!doctype html><title>Sign-in failed</title><p>{why}</p><a href="/login">Back to sign-in</a>' for status, why in
              ((401, "Sign-in failed or took too long. Please try again."), (403, "Your account has no access to this Console."))}


@dataclass(frozen=True)
class Key:
    role: str
    tenant: str | None
    digest: bytes = field(repr=False)
    expires: float | None = None
    name: str | None = None  # Whose key it is, for the audit log.

    @property
    def actor(self):
        return self.role if self.tenant is None else f"{self.role}:{self.tenant}"


@dataclass(frozen=True)
class Session:
    key: Key
    expires: float
    csrf: str = field(repr=False)
    sso: bool = False


def read_keys(path):
    keys = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            role, tenant, digest, *extra = line.split()
            names = [part.removeprefix("name=") for part in extra if part.startswith("name=")]
            end = [part for part in extra if not part.startswith("name=")]
            if len(end) > 1 or len(names) > 1 or not all(name and name.isprintable() for name in names):
                raise ValueError
            if role not in ROLES or not tenant.isprintable() or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise ValueError
            value = bytes.fromhex(digest)
            if value in keys:
                raise ValueError
            keys[value] = Key(role, None if tenant == "-" else tenant, value, timestamp(*end) if end else None, *names)
    except (OSError, ValueError):
        raise ValueError("Cannot load Console keys file") from None
    return keys


def version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


class ConsoleAuth:
    def __init__(self, filename, oidc=None, shared=None):
        self.shared = shared  # A SharedSessions, when several Consoles run. Then self.sessions stays empty.
        if oidc is not None and not oidc.roles:
            raise ValueError("Console OIDC needs roles_claim and roles")
        self.oidc = oidc
        self.sso = Sso(oidc, oidc.login) if oidc is not None and oidc.login is not None else None
        self.path = Path(filename).absolute() if filename else None
        self.version = version(self.path) if self.path else None
        self.keys = read_keys(self.path) if self.path else {}
        self.sessions = {}
        self.registry = CollectorRegistry()
        self.rejections = Counter("console_auth_rejections_total", "Rejected Console authentication or authorization",
                                  ("reason",), registry=self.registry)
        for reason in REASONS:
            self.rejections.labels(reason)
        self.reload_failures = Counter("console_auth_reload_failures_total",
                                       "Console key reload failures that retained previous keys",
                                       registry=self.registry)
        self.audit = AuditTrail("console", REASONS, self.registry)
        self.audit.configure()

    async def reload(self, interval):
        while True:
            await asyncio.sleep(interval)
            try:
                current = await asyncio.to_thread(version, self.path)
                if current == self.version:
                    continue
                keys = await asyncio.to_thread(read_keys, self.path)
                before, self.keys = self.keys, keys
                self.sessions = {sid: session for sid, session in self.sessions.items()
                                 if session.sso or keys.get(session.key.digest) == session.key}
                self.version = current
                self.audit.keep_actors({"anonymous"} | {key.actor for key in keys.values()})
            except (OSError, ValueError):
                self.reload_failures.inc()
                logging.getLogger(__name__).error("Console key reload failed; keeping previous keys")
                await self.audit.record("service", "key_reload", "failed")
            else:
                await self.audit.record("service", "key_reload", "ok")
                await self.audit.key_changes(*({digest: (key.name or key.actor, key) for digest, key in found.items()}
                                               for found in (before, self.keys)))

    async def reject(self, reason, key=None):
        self.rejections.labels(reason).inc()
        request_id = str(uuid4())
        await self.audit.record(key.actor if key else "anonymous", "auth_rejected", reason,
                                key_id=key and key.name, request_id=request_id, **where(REQUEST.get()))
        headers = {"Cache-Control": "no-store", "X-Request-Id": request_id}
        if reason in {"missing", "invalid"}:
            headers["WWW-Authenticate"] = "Bearer"
            raise web.HTTPUnauthorized(headers=headers)
        raise web.HTTPForbidden(headers=headers)

    def api_key(self, headers):
        token = bearer(headers)
        if token:
            key, _ = match_credential(self.keys.values(), token)
            if key and (key.expires is None or time() < key.expires):
                return key
        return None

    async def authenticate(self, headers):
        token = bearer(headers)
        if token and self.oidc and looks_like_jwt(token):
            # OIDC bearer tokens are checked on every request and never create a session.
            try:
                claims = await self.oidc.decode(token, self.oidc.audience)
                identity = self.oidc.identity(claims)
            except OidcError as error:
                if error.reason == "tenant":
                    await self.reject("tenant")
                return None
            return await self.oidc_key(identity, token, claims)
        return self.api_key(headers)

    async def oidc_key(self, identity, owner, claims):
        tenant, roles = identity
        role = max(roles, key=ROLES.index, default=None)
        if role is None:
            await self.reject("role")
        return Key(role, None if tenant == "-" else tenant, sha256(owner.encode()).digest(), name=person(claims))

    def who(self, key, session):
        """A name for the history of decisions: the person if known, else the key. None for a token that will never come back."""
        if name := getattr(key, "name", None):
            return name
        return f"{key.actor} {key.digest.hex()[:8]}" if session or key.digest in self.keys else None

    async def health(self, request):
        return web.Response(body=b"console_up 1\n" + generate_latest(self.registry),
                            headers={"Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store"})

    async def login(self, request):
        if request.content_type != "application/json":
            await self.reject("missing")
        try:
            body = await request.json()
            value = body.get("key") if isinstance(body, dict) else None
        except (ValueError, LookupError, RecursionError):
            value = None
        if not isinstance(value, str) or not value:
            await self.reject("missing")
        key = self.api_key([f"Bearer {value}"])
        if key is None:
            await self.reject("invalid")
        seconds = SESSION_SECONDS if key.expires is None else min(SESSION_SECONDS, max(1, key.expires - time()))
        response = web.Response()
        response.content_type = "application/json"
        response.text = json.dumps({"csrf_token": await self.open_session(response, key, seconds)})
        return response

    async def open_session(self, response, key, seconds, sso=False):
        """Add a session and its cookie to the response. Returns the CSRF token."""
        sid, csrf = token_urlsafe(), token_urlsafe()
        if self.shared:
            await self.shared.add(sid, key.digest, seconds, {
                "key": [key.role, key.tenant, key.digest.hex(), key.expires, key.name], "csrf": csrf, "sso": sso}, MAX_SESSIONS)
        else:
            self.keep(sid, Session(key, monotonic() + seconds, csrf, sso))
        await self.audit.record(key.actor, "sign_in", "ok", key_id=key.name, **where(REQUEST.get()))
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(COOKIE, sid, max_age=int(seconds), path="/", secure=True, httponly=True, samesite="Strict")
        return csrf

    def keep(self, sid, session):
        now = monotonic()
        self.sessions = {sid: session for sid, session in self.sessions.items() if session.expires > now}
        if len(self.sessions) >= MAX_SESSIONS:
            # Drop the oldest session of whoever has the most, so that one key cannot sign the others out.
            owner = Tally(session.key.digest for session in self.sessions.values()).most_common(1)[0][0]
            del self.sessions[next(sid for sid, session in self.sessions.items() if session.key.digest == owner)]
        self.sessions[sid] = session

    async def session(self, sid):
        """The session of a cookie, or None when it is unknown or over."""
        if self.shared:
            found = await self.shared.find(sid)
            if found is None:
                return None
            (role, tenant, digest, expires, name), end = found[0]["key"], found[1]
            session = Session(Key(role, tenant, bytes.fromhex(digest), expires, name), end, found[0]["csrf"], found[0]["sso"])
            # reload() ends the sessions of a removed key only in its own process.
            if not session.sso and self.keys.get(session.key.digest) != session.key:
                return None
        else:
            session = self.sessions.get(sid)
        if session and (session.expires <= monotonic() or (session.key.expires or time() + 1) <= time()):
            await self.end(sid)
            return None
        return session

    async def end(self, sid):
        if self.shared:
            await self.shared.remove(sid)
        else:
            self.sessions.pop(sid, None)

    async def share_sso(self):
        if self.shared and self.sso.used_elsewhere is None:
            self.sso.key, self.sso.used_elsewhere = await self.shared.sso_key(), self.shared.use

    async def sso_start(self, request):
        await self.share_sso()
        state, url = self.sso.start()
        response = web.HTTPFound(url, headers={"Cache-Control": "no-store"})
        # Lax, because the provider sends the browser back here from another site.
        response.set_cookie(SSO_COOKIE, state, max_age=PENDING_SECONDS, path="/", secure=True, httponly=True, samesite="Lax")
        return response

    async def sso_callback(self, request):
        await self.share_sso()
        try:
            try:
                claims = await self.sso.finish(request.cookies.get(SSO_COOKIE), request.query.get("state"),
                                               request.query.get("code"))
                identity = self.oidc.identity(claims)
            except OidcError as error:
                await self.reject(error.reason)
            key = await self.oidc_key(identity, str(claims.get("sub")), claims)
        except web.HTTPException as error:
            error.content_type = "text/html"
            error.text = SSO_FAILED[error.status]
            error.del_cookie(SSO_COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
            raise
        # A redirect here would still count as coming from the provider's site, and the browser would hold back the
        # Strict session cookie. A page of our own that moves on does not have that problem.
        response = web.Response(text=SSO_DONE, content_type="text/html")
        await self.open_session(response, key, min(SESSION_SECONDS, max(1, claims["exp"] - time())), sso=True)
        response.del_cookie(SSO_COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
        return response

    async def logout(self, request):
        """End the session on the server. SameSite=Strict keeps other sites from sending the cookie here."""
        sid = request.cookies.get(COOKIE)
        session = await self.session(sid) if sid else None
        if session:
            await self.end(sid)
            await self.audit.record(session.key.actor, "sign_out", "ok", key_id=session.key.name, **where(request))
        response = web.Response(status=204, headers={"Cache-Control": "no-store"})
        response.del_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Strict")
        return response

    @web.middleware
    async def middleware(self, request, handler):
        if "\x00" in request.raw_path or "%00" in request.raw_path.lower():
            raise web.HTTPBadRequest(text="null byte in path")
        REQUEST.set(request)
        route = request.match_info.route.name
        if (request.method, route) in {("GET", "healthz"), ("GET", "sign_in"), ("POST", "login"),
                                       ("POST", "logout"), ("GET", "sso_start"), ("GET", "sso_callback")}:
            return await handler(request)

        headers = request.headers.getall("Authorization", [])
        sid = request.cookies.get(COOKIE)
        session = None
        if headers:
            key = await self.authenticate(headers)
        elif sid:
            session = await self.session(sid)
            key = session.key if session else None
        else:
            await self.reject("missing")
        if key is None:
            await self.reject("invalid")
        request["key"], request["session"], request["who"] = key, session, self.who(key, session)

        operator_write = key.role == "operator" and request.method == "POST" and route in OPERATOR_WRITES
        if key.role != "admin" and (request.method != "GET" and not operator_write
                                    or (key.role == "viewer" and route in OPERATOR_ROUTES)):
            await self.reject("role", key)
        if key.tenant is not None and route not in TENANT_ROUTES:
            await self.reject("tenant", key)
        if route == "whatif" and key.tenant is not None and any(
            group != key.tenant for group in request.query.getall("group", [])
        ):
            await self.reject("tenant", key)
        if session and request.method not in READ_METHODS:
            csrf = request.headers.getall("X-CSRF-Token", [])
            if len(csrf) != 1 or not csrf[0].isascii() or not compare_digest(csrf[0], session.csrf):
                await self.reject("csrf", key)

        if headers:
            await self.audit.used(key.actor, key.name, request)
        request["tenant"] = key.tenant
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        return response
