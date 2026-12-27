from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import hmac
import re


REASONS = ("missing", "unknown", "scope", "group_mismatch", "expired", "revoked", "tenant")


@dataclass(frozen=True)
class Credential:
    tenant: str
    digest: bytes = field(repr=False)
    scopes: frozenset[str]
    not_before: float | None
    not_after: float | None
    revoked: bool
    key_id: str = ""

    @property
    def label(self):
        return f"{self.tenant}/{self.key_id}"


def timestamp(value):
    if value is None:
        return None
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError
        return value.timestamp()
    except (ValueError, OSError, OverflowError):
        raise ValueError("Key lifecycle timestamps must include a timezone") from None


def parse_tenants(raw):
    if not isinstance(raw, list):
        raise ValueError("tenants must be a list")
    credentials, seen_names, seen_digests = [], set(), set()
    for tenant in raw:
        if not isinstance(tenant, dict) or tenant.keys() - {"name", "keys", "scopes"}:
            raise ValueError("Invalid tenant entry")
        name = tenant.get("name")
        scopes = tenant.get("scopes", ["infer"])
        keys = tenant.get("keys")
        if (not isinstance(name, str) or not name or name.strip() != name
                or not name.isprintable() or name in seen_names):
            raise ValueError("Tenant names must be unique, nonempty and printable")
        if not isinstance(scopes, list) or not all(isinstance(scope, str) and scope for scope in scopes):
            raise ValueError("Tenant scopes must be a list of nonempty strings")
        if not isinstance(keys, list):
            raise ValueError("Tenant keys must be a list")
        seen_names.add(name)
        seen_ids = set()
        for key in keys:
            if not isinstance(key, dict) or key.keys() - {"id", "sha256", "not_before", "not_after", "revoked_at"}:
                raise ValueError("Invalid tenant key entry")
            key_id, digest = key.get("id"), key.get("sha256")
            if not isinstance(key_id, str) or not key_id or key_id in seen_ids:
                raise ValueError("Key IDs must be unique and nonempty within each tenant")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise ValueError("Key digests must be SHA-256 hex")
            digest = bytes.fromhex(digest)
            if digest in seen_digests:
                raise ValueError("Key digests must be unique")
            start = timestamp(key.get("not_before"))
            end = timestamp(key.get("not_after"))
            if start is not None and end is not None and start >= end:
                raise ValueError("Key not_after must be later than not_before")
            revoked = timestamp(key.get("revoked_at")) is not None
            seen_ids.add(key_id)
            seen_digests.add(digest)
            credentials.append(Credential(name, digest, frozenset(scopes), start, end, revoked, key_id))
    return tuple(credentials)


def bearer(values):
    if len(values) != 1:
        return None
    scheme, _, token = values[0].partition(" ")
    if scheme.lower() != "bearer" or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        return None
    return token


def match_credential(credentials, token):
    digest = sha256(token.encode("ascii")).digest()
    matched = None
    for credential in credentials:
        if hmac.compare_digest(digest, credential.digest):
            matched = credential
    return matched, digest


def authenticate(credentials, token, claimed_groups, now):
    """Return (tenant, rejection reason or None, key digest, scopes)."""
    matched, digest = match_credential(credentials, token)
    if matched is None:
        return None, "unknown", digest, frozenset()
    if matched.revoked:
        return None, "revoked", digest, frozenset()
    if ((matched.not_before is not None and now < matched.not_before)
            or (matched.not_after is not None and now >= matched.not_after)):
        return None, "expired", digest, frozenset()
    if "infer" not in matched.scopes:
        return matched.tenant, "scope", digest, matched.scopes
    if any(group != matched.tenant for group in claimed_groups):
        return matched.tenant, "group_mismatch", digest, matched.scopes
    return matched.tenant, None, digest, matched.scopes

