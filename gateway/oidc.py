"""OIDC bearer JWT verification shared by the Gateway and the Console."""
import asyncio
import json
import logging
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import aiohttp
import yaml

try:
    import jwt
except ImportError:  # The DGX ops venv has no PyJWT until it is installed; the Gateway still imports.
    jwt = None

ALGORITHMS = frozenset(("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"))
FIELDS = {"issuer", "audience", "jwks_uri", "algorithms", "tenant_claim", "roles_claim", "tenants", "roles",
          "jwks_ttl_s", "jwks_min_refresh_s", "leeway_s", "login"}
MAX_JWKS_BYTES = 1 << 20


class OidcError(Exception):
    """reason is "invalid" (401) or "tenant" (403)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def looks_like_jwt(token):
    return token.count(".") == 2


def person(claims):
    """The name of the signed-in person for an audit log or a timeline, or None."""
    name = claims.get("preferred_username") or claims.get("sub")
    return name[:100] if isinstance(name, str) and name.strip() and name.isprintable() else None


async def fetch_jwks(uri):
    # A redirect could move the key fetch off the configured https host, so it counts as a failure.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session, \
            session.get(uri, allow_redirects=False) as reply:
        body = bytearray()
        async for chunk in reply.content.iter_chunked(65536):
            body += chunk
            if len(body) > MAX_JWKS_BYTES:
                raise OSError("JWKS too large")
        if reply.status != 200:
            raise OSError("JWKS fetch failed")
        return json.loads(body)


def text(data, name):
    value = data.get(name)
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ValueError(f"oidc.{name} must be a nonempty string")
    return value


def seconds(data, name, default):
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 86400:
        raise ValueError(f"oidc.{name} must be between 0 and 86400 seconds")
    return value


def mapping(data, name, allowed=None):
    value = data.get(name)
    if (not isinstance(value, dict) or not value
            or any(not isinstance(k, str) or not isinstance(v, str) or not v for k, v in value.items())
            or (allowed is not None and not set(value.values()) <= allowed)):
        raise ValueError(f"oidc.{name} must map claim values to nonempty names")
    return value


class Oidc:
    def __init__(self, data, fetch=fetch_jwks):
        if jwt is None:
            raise ValueError("oidc needs PyJWT[crypto]; install the ops extra")
        if not isinstance(data, dict) or data.keys() - FIELDS:
            raise ValueError("Invalid oidc configuration")
        self.issuer, self.audience = text(data, "issuer"), text(data, "audience")
        self.jwks_uri = text(data, "jwks_uri")
        parts = urlsplit(self.jwks_uri)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1"}):
            raise ValueError("oidc.jwks_uri must be https, or http on localhost")
        algorithms = data.get("algorithms", ["RS256", "ES256"])
        if not isinstance(algorithms, list) or not algorithms or not set(algorithms) <= ALGORITHMS:
            raise ValueError("oidc.algorithms must be a nonempty list of asymmetric algorithms")
        self.algorithms = frozenset(algorithms)
        self.tenant_claim = text(data, "tenant_claim")
        self.tenants = mapping(data, "tenants")
        self.roles_claim = text(data, "roles_claim") if "roles_claim" in data else None
        self.roles = mapping(data, "roles", {"viewer", "operator", "admin"}) if "roles" in data else {}
        if bool(self.roles_claim) != bool(self.roles):
            raise ValueError("oidc.roles_claim and oidc.roles go together")
        self.ttl = seconds(data, "jwks_ttl_s", 300)
        self.min_refresh = seconds(data, "jwks_min_refresh_s", 30)
        self.leeway = seconds(data, "leeway_s", 30)
        self.login = data.get("login")  # Browser sign-in, used and checked by the Console only.
        self.fetch = fetch
        self.keys, self.loaded, self.refreshed = {}, None, None
        self.lock = asyncio.Lock()

    def fresh(self, now):
        return self.loaded is not None and now - self.loaded < self.ttl

    async def key_for(self, kid):
        now = monotonic()
        if self.fresh(now) and kid in self.keys:
            return self.keys[kid]
        async with self.lock:
            now = monotonic()
            if self.fresh(now) and kid in self.keys:
                return self.keys[kid]
            # An unknown kid or an expired cache refreshes at most once per jwks_min_refresh_s.
            if self.refreshed is None or now - self.refreshed >= self.min_refresh:
                self.refreshed = now
                try:
                    self.keys, self.loaded = parse_jwks(await self.fetch(self.jwks_uri)), now
                except (OSError, ValueError, RecursionError, asyncio.TimeoutError, aiohttp.ClientError) as error:
                    # Keep serving the previous keys; exp is still enforced. Without any, every token gets a 401.
                    logging.getLogger(__name__).warning("OIDC signing keys could not be loaded from %s: %s",
                                                        self.jwks_uri, type(error).__name__)
            return self.keys.get(kid)

    async def verify(self, token):
        """Return (tenant, role names) or raise OidcError."""
        return self.identity(await self.decode(token, self.audience))

    async def decode(self, token, audience):
        """Return the claims of a valid token for this audience or raise OidcError."""
        try:
            header = jwt.get_unverified_header(token)
            alg, kid = header.get("alg"), header.get("kid")
            if alg not in self.algorithms or not isinstance(kid, str) or not kid:
                raise OidcError("invalid")
            entry = await self.key_for(kid)
            if entry is None or entry[1] not in (None, alg):
                raise OidcError("invalid")
            return jwt.decode(token, entry[0].key, algorithms=[alg], issuer=self.issuer, audience=audience,
                              leeway=self.leeway, options={"require": ["exp", "iss", "aud"]})
        except (jwt.PyJWTError, ValueError, TypeError, RecursionError):
            raise OidcError("invalid") from None

    def identity(self, claims):
        raw = claims.get(self.tenant_claim)
        tenant = self.tenants.get(raw) if isinstance(raw, str) else None
        if tenant is None:
            raise OidcError("tenant")
        raw = claims.get(self.roles_claim) if self.roles_claim else None
        values = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
        return tenant, {self.roles[value] for value in values if isinstance(value, str) and value in self.roles}


def parse_jwks(data):
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise ValueError("Invalid JWKS")
    keys = {}
    for item in data["keys"]:
        if not isinstance(item, dict) or not isinstance(item.get("kid"), str) or item.get("use", "sig") != "sig":
            continue
        try:
            keys[item["kid"]] = (jwt.PyJWK(item), item.get("alg"))
        except jwt.PyJWTError:
            continue
    return keys


def from_file(path):
    try:
        return Oidc(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError):
        raise ValueError("Cannot load OIDC configuration file") from None
