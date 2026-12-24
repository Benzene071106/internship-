"""Make a Console key: python -m console.keys new ROLE [--tenant NAME] [--name PERSON] [--days N] [--file PATH]"""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from secrets import token_urlsafe

from console.auth import ROLES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new")
    new.add_argument("role", choices=ROLES)
    new.add_argument("--tenant", default="-", help="limit the key to one tenant (default: every tenant)")
    new.add_argument("--name", help="whose key it is, for the audit log")
    new.add_argument("--days", type=int, help="the key stops working after this many days (default: never)")
    new.add_argument("--file", help="append the digest line to this OPS_CONSOLE_KEYS_FILE")
    args = parser.parse_args()
    # The key file is split on whitespace, so a tenant name with a space cannot be scoped.
    if not args.tenant.isprintable() or args.tenant.split() != [args.tenant]:
        parser.error("tenant must be printable and must not contain spaces")
    if args.name is not None and (not args.name.isprintable() or args.name.split() != [args.name]):
        parser.error("name must be printable and must not contain spaces")
    if args.days is not None and not 1 <= args.days <= 3650:
        parser.error("days must be between 1 and 3650")
    key = token_urlsafe(32)
    line = f"{args.role} {args.tenant} {sha256(key.encode('ascii')).hexdigest()}"
    if args.name:
        line += f" name={args.name}"
    if args.days:
        line += " " + (datetime.now(timezone.utc) + timedelta(days=args.days)).isoformat(timespec="seconds")
    if args.file:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        with open(args.file, "a", encoding="utf-8", opener=lambda name, _: os.open(name, flags, 0o600)) as stream:
            stream.write(line + "\n")
    print(f"Console key (shown once): {key}")
    print(f"Key file line: {line}")


if __name__ == "__main__":
    main()
