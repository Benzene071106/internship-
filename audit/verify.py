import argparse
import re

from .log import GENESIS, BrokenChain, verify


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify an operational audit chain")
    parser.add_argument("file")
    parser.add_argument("--expect-head")
    parser.add_argument("--prev-head", default=GENESIS)
    parser.add_argument("--expect-count", type=int)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-f0-9]{64}", args.prev_head):
        parser.error("--prev-head must be 64 lowercase hex characters")
    if args.expect_head is not None and not re.fullmatch(r"[a-f0-9]{64}", args.expect_head):
        parser.error("--expect-head must be 64 lowercase hex characters")
    if args.expect_count is not None and args.expect_count < 0:
        parser.error("--expect-count must be nonnegative")
    try:
        head, count = verify(args.file, prev_head=args.prev_head, expect_head=args.expect_head, expect_count=args.expect_count)
    except BrokenChain as exc:
        print(exc)
        return 1
    except OSError:
        print("Cannot read audit file")
        return 1
    print(f"OK: {count} records, head {head}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
