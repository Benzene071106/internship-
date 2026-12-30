"""Keys for the notifier's HTTP API.

The key file has one line per key: NAME SCOPE SHA256HEX. The scope "operator" may read and act on incidents,
and NAME is written to the timeline. The scope "alerts" may only post alerts. The scope "runner" may only fetch, start and
finish approved remedies.

Make a key with: python -m incidents.auth new NAME [--scope alerts] [--file PATH]
"""
import argparse
from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sys

from prometheus_client import Counter

from gateway.auth import bearer, match_credential

SCOPES = ("operator", "alerts", "runner")


@dataclass(frozen=True)
class Key:
    name: str
    scope: str
    digest: bytes = field(repr=False)


def read_keys(path):
    keys = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 3 or parts[1] not in SCOPES or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[2]):
            raise ValueError("Invalid line in the notifier key file")
        key = Key(parts[0], parts[1], bytes.fromhex(parts[2]))
        if key.digest in keys:
            raise ValueError("Duplicate key in the notifier key file")
        keys[key.digest] = key
    if not keys:
        raise ValueError("The notifier key file has no keys")
    return tuple(keys.values())


def version(path):
    stat = Path(path).stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


class Keys:
    def __init__(self, path, registry):
        self.path = Path(path)
        self.version, self.keys = version(self.path), read_keys(self.path)
        self.reloads = []  # Keys before and after each reload, or None if it failed, until the audit log has them.
        self.rejections = Counter("incident_api_rejections_total", "Rejected notifier API requests", ("reason",),
                                  registry=registry)
        for reason in ("missing", "unknown", "scope"):
            self.rejections.labels(reason)

    def reload(self):
        """Pick up a changed file. A broken one keeps the previous keys, so alerts still arrive."""
        try:
            current = version(self.path)
            if current != self.version:
                self.version = current
                before, self.keys = self.keys, read_keys(self.path)
                self.reloads.append((before, self.keys))
        except (OSError, ValueError) as error:
            self.reloads.append(None)
            print(f"notify: key file reload failed ({type(error).__name__}); keeping previous keys", file=sys.stderr, flush=True)

    def check(self, headers, scope):
        """Return (key, None) or (None, reason)."""
        self.reload()
        token = bearer(headers)
        key = match_credential(self.keys, token)[0] if token else None
        reason = None if key and key.scope == scope else "scope" if key else "unknown" if headers else "missing"
        if reason:
            self.rejections.labels(reason).inc()
            return None, reason
        return key, None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new")
    new.add_argument("name")
    new.add_argument("--scope", choices=SCOPES, default="operator")
    new.add_argument("--file", help="append the digest line to this key file")
    args = parser.parse_args()
    if not args.name.isprintable() or args.name.split() != [args.name]:
        parser.error("name must be printable and must not contain spaces")
    key = token_urlsafe(32)
    line = f"{args.name} {args.scope} {sha256(key.encode('ascii')).hexdigest()}"
    if args.file:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        with open(args.file, "a", encoding="utf-8", opener=lambda path, _: os.open(path, flags, 0o600)) as stream:
            stream.write(line + "\n")
    print(f"Notifier key (shown once): {key}")
    print(f"Key file line: {line}")


if __name__ == "__main__":
    main()
