"""Make a Console key: python -m console.keys new ROLE [--tenant NAME] [--file PATH]"""
import argparse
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
    new.add_argument("--file", help="append the digest line to this OPS_CONSOLE_KEYS_FILE")
    args = parser.parse_args()
    # The key file is split on whitespace, so a tenant name with a space cannot be scoped.
    if not args.tenant.isprintable() or args.tenant.split() != [args.tenant]:
        parser.error("tenant must be printable and must not contain spaces")
    key = token_urlsafe(32)
    line = f"{args.role} {args.tenant} {sha256(key.encode('ascii')).hexdigest()}"
    if args.file:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        with open(args.file, "a", encoding="utf-8", opener=lambda name, _: os.open(name, flags, 0o600)) as stream:
            stream.write(line + "\n")
    print(f"Console key (shown once): {key}")
    print(f"Key file line: {line}")


if __name__ == "__main__":
    main()
