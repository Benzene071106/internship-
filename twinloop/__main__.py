"""CLI entry point for the advisory twin."""
from sys import argv


def main(args=None):
    args = argv[1:] if args is None else args
    if args[:1] == ["preflight"]:
        from twinloop.f2_preflight import main as preflight

        return preflight(args[1:])
    from twinloop.commands import main as commands

    return commands(args)


if __name__ == "__main__":
    raise SystemExit(main())
