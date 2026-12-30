"""Browser sign-in through an OIDC provider: authorization code flow with PKCE, state and nonce."""
import base64
from hashlib import sha256
from hmac import compare_digest, digest
import json
from secrets import token_bytes, token_urlsafe
from time import time
from urllib.parse import quote, urlencode, urlsplit

import aiohttp

from audit.secrets import read_secret
from gateway.oidc import OidcError

FIELDS = {"client_id", "authorization_endpoint", "token_endpoint", "redirect_uri", "scopes"}
CALLBACK = "/login/oidc/callback"
PENDING_SECONDS = 600
MAX_USED = 1024
MAX_REPLY_BYTES = 1 << 20


def secure_url(value):
    parts = urlsplit(value) if isinstance(value, str) else None
    return bool(parts and parts.netloc and not parts.fragment and (
        parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1"})))


class Sso:
    def __init__(self, oidc, data):
        if not isinstance(data, dict) or data.keys() - FIELDS:
            raise ValueError("Invalid oidc.login configuration")
        self.client_id = data.get("client_id")
        if not isinstance(self.client_id, str) or not self.client_id:
            raise ValueError("oidc.login.client_id must be a nonempty string")
        for name in ("authorization_endpoint", "token_endpoint", "redirect_uri"):
            if not secure_url(data.get(name)):
                raise ValueError(f"oidc.login.{name} must be https, or http on localhost")
        self.authorization_endpoint, self.token_endpoint = data["authorization_endpoint"], data["token_endpoint"]
        self.redirect_uri = data["redirect_uri"]
        if urlsplit(self.redirect_uri).path != CALLBACK:
            raise ValueError(f"oidc.login.redirect_uri must end in {CALLBACK}")
        self.scopes = data.get("scopes", ["openid"])
        if (not isinstance(self.scopes, list) or "openid" not in self.scopes
                or not all(isinstance(scope, str) and scope and " " not in scope for scope in self.scopes)):
            raise ValueError("oidc.login.scopes must be a list that includes openid")
        self.oidc = oidc
        self.secret = read_secret("OPS_CONSOLE_OIDC_CLIENT_SECRET")  # None for a public client; PKCE is always used.
        self.key = token_bytes(32)
        self.used = {}
        self.used_elsewhere = None  # With several Consoles: asks the shared store, and tells it.

    def secrets(self, state):
        """The nonce and PKCE verifier of a state. Anyone may start a sign-in, so nothing is stored for it: a table could be
        flooded until it drops the sign-ins of others. A state with a changed time or text gives a wrong nonce."""
        return tuple(base64.urlsafe_b64encode(digest(self.key, f"{use} {state}".encode(), "sha256")).rstrip(b"=").decode()
                     for use in ("nonce", "verifier"))

    def start(self):
        """Return (state, URL to send the browser to)."""
        state = f"{int(time()) + PENDING_SECONDS}.{token_urlsafe(32)}"
        nonce, verifier = self.secrets(state)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = urlencode({"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri,
                           "scope": " ".join(self.scopes), "state": state, "nonce": nonce,
                           "code_challenge": challenge, "code_challenge_method": "S256"})
        return state, self.authorization_endpoint + ("&" if urlsplit(self.authorization_endpoint).query else "?") + query

    async def finish(self, cookie_state, state, code):
        """Exchange the code and return the verified ID token claims, or raise OidcError."""
        # The cookie ties the answer to the browser that asked, so a link prepared by someone else is refused.
        if not all(isinstance(value, str) and value and value.isascii() for value in (cookie_state, state, code)):
            raise OidcError("invalid")
        if not compare_digest(cookie_state, state):
            raise OidcError("invalid")
        now, end = time(), state.partition(".")[0]
        if not (end.isdecimal() and len(end) < 16 and now < int(end) <= now + PENDING_SECONDS) or state in self.used:
            raise OidcError("invalid")
        nonce, verifier = self.secrets(state)
        claims = await self.oidc.decode(await self.exchange(code, verifier), self.client_id)
        if not isinstance(claims.get("nonce"), str) or not compare_digest(claims["nonce"].encode(), nonce.encode()):
            raise OidcError("invalid")
        if isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and claims.get("azp") != self.client_id:
            raise OidcError("invalid")
        if self.used_elsewhere and not await self.used_elsewhere(state, int(end) - now):
            raise OidcError("invalid")
        # Only a completed sign-in is remembered. The provider also accepts each code once.
        self.used = {old: expires for old, expires in self.used.items() if expires > now}
        if len(self.used) >= MAX_USED:
            del self.used[next(iter(self.used))]
        self.used[state] = int(end)
        return claims

    async def exchange(self, code, verifier):
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri, "code_verifier": verifier}
        headers = {"Accept": "application/json"}
        if self.secret:
            pair = f"{quote(self.client_id, safe='')}:{quote(self.secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form["client_id"] = self.client_id
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session, \
                    session.post(self.token_endpoint, data=form, headers=headers, allow_redirects=False) as reply:
                body = bytearray()
                async for chunk in reply.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_REPLY_BYTES:
                        raise OidcError("invalid")
                token = json.loads(body).get("id_token") if reply.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError, AttributeError, RecursionError):
            raise OidcError("invalid") from None
        if not isinstance(token, str):
            raise OidcError("invalid")
        return token
