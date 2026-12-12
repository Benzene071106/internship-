"""CLI entry point for the advisory twin."""
from argparse import ArgumentParser
from sys import argv


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight",))
    parser.parse_args(argv[1:2])
    from twinloop.f2_preflight import main as preflight

    preflight(argv[2:])


if __name__ == "__main__":
    main()
