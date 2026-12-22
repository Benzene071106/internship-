"""Authentication and route policy for the Ops Console."""
import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import logging
from pathlib import Path
import re
from secrets import token_urlsafe
from time import monotonic

from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest

from audit.trail import AuditTrail
from gateway.auth import bearer, match_credential
from gateway.oidc import OidcError, looks_like_jwt

ROLES = ("viewer", "operator", "admin")
REASONS = ("missing", "invalid", "role", "tenant", "csrf")
COOKIE = "__Host-console_session"
SESSION_SECONDS = 3600
MAX_SESSIONS = 1024
READ_METHODS = {"GET", "HEAD"}
OPERATOR_ROUTES = {"whatif", "blame"}
TENANT_ROUTES = {"index", "static", "state", "curves", "whatif"}


@dataclass(frozen=True)
class Key:
    role: str
    tenant: str | None
    digest: bytes = field(repr=False)

    @property
    def actor(self):
        return self.role if self.tenant is None else f"{self.role}:{self.tenant}"


@dataclass(frozen=True)
class Session:
    key: Key
    expires: float
    csrf: str = field(repr=False)


def read_keys(path):
    keys = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            role, tenant, digest = line.split()
            if role not in ROLES or not tenant.isprintable() or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise ValueError
            value = bytes.fromhex(digest)
            if value in keys:
                raise ValueError
            keys[value] = Key(role, None if tenant == "-" else tenant, value)
    except (OSError, ValueError):
        raise ValueError("Cannot load Console keys file") from None
    return keys


def version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


class ConsoleAuth:
    def __init__(self, filename, oidc=None):
        if oidc is not None and not oidc.roles:
            raise ValueError("Console OIDC needs roles_claim and roles")
        self.oidc = oidc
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
                self.keys = keys
                self.sessions = {sid: session for sid, session in self.sessions.items()
                                 if keys.get(session.key.digest) == session.key}
                self.version = current
                self.audit.keep_actors({"anonymous"} | {key.actor for key in keys.values()})
            except (OSError, ValueError):
                self.reload_failures.inc()
                logging.getLogger(__name__).error("Console key reload failed; keeping previous keys")
                await self.audit.record("service", "key_reload", "failed")
            else:
                await self.audit.record("service", "key_reload", "ok")

    async def reject(self, reason, key=None):
        self.rejections.labels(reason).inc()
        await self.audit.record(key.actor if key else "anonymous", "auth_rejected", reason)
        headers = {"Cache-Control": "no-store"}
        if reason in {"missing", "invalid"}:
            headers["WWW-Authenticate"] = "Bearer"
            raise web.HTTPUnauthorized(headers=headers)
        raise web.HTTPForbidden(headers=headers)

    def api_key(self, headers):
        token = bearer(headers)
        if token:
            key, _ = match_credential(self.keys.values(), token)
            return key
        return None

    async def authenticate(self, headers):
        token = bearer(headers)
        if token and self.oidc and looks_like_jwt(token):
            # OIDC bearer tokens are checked on every request and never create a session.
            try:
                tenant, roles = await self.oidc.verify(token)
            except OidcError as error:
                if error.reason == "tenant":
                    await self.reject("tenant")
                return None
            role = max(roles, key=ROLES.index, default=None)
            if role is None:
                await self.reject("role")
            return Key(role, None if tenant == "-" else tenant, sha256(token.encode()).digest())
        return self.api_key(headers)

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
        now = monotonic()
        self.sessions = {sid: session for sid, session in self.sessions.items() if session.expires > now}
        if len(self.sessions) >= MAX_SESSIONS:
            del self.sessions[next(iter(self.sessions))]
        sid, csrf = token_urlsafe(), token_urlsafe()
        self.sessions[sid] = Session(key, now + SESSION_SECONDS, csrf)
        await self.audit.record(key.actor, "sign_in", "ok")
        response = web.json_response({"csrf_token": csrf}, headers={"Cache-Control": "no-store"})
        response.set_cookie(COOKIE, sid, max_age=SESSION_SECONDS, path="/",
                            secure=True, httponly=True, samesite="Strict")
        return response

    async def logout(self, request):
        """End the session on the server. SameSite=Strict keeps other sites from sending the cookie here."""
        session = self.sessions.pop(request.cookies.get(COOKIE), None)
        if session:
            await self.audit.record(session.key.actor, "sign_out", "ok")
        response = web.Response(status=204, headers={"Cache-Control": "no-store"})
        response.del_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Strict")
        return response

    @web.middleware
    async def middleware(self, request, handler):
        route = request.match_info.route.name
        if (request.method, route) in {("GET", "healthz"), ("GET", "sign_in"), ("POST", "login"),
                                       ("POST", "logout")}:
            return await handler(request)

        headers = request.headers.getall("Authorization", [])
        sid = request.cookies.get(COOKIE)
        session = None
        if headers:
            key = await self.authenticate(headers)
        elif sid:
            session = self.sessions.get(sid)
            if session and session.expires <= monotonic():
                self.sessions.pop(sid, None)
                session = None
            key = session.key if session else None
        else:
            await self.reject("missing")
        if key is None:
            await self.reject("invalid")

        if key.role != "admin" and (request.method != "GET"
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

        request["tenant"] = key.tenant
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        return response
