import argparse
from hashlib import sha256
import json
from secrets import token_urlsafe


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new")
    new.add_argument("tenant")
    args = parser.parse_args()
    if not args.tenant or args.tenant.strip() != args.tenant or not args.tenant.isprintable():
        parser.error("tenant must be nonempty and printable")
    key = token_urlsafe(32)
    key_id = token_urlsafe(8)
    print(f"Bearer key (shown once): {key}")
    print(f"- name: {json.dumps(args.tenant)}")
    print("  keys:")
    print(f"    - id: {json.dumps(key_id)}")
    print(f"      sha256: {json.dumps(sha256(key.encode('ascii')).hexdigest())}")


if __name__ == "__main__":
    main()

