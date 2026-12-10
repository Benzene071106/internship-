"""Plan or run one operator-approved Stage 9 injection."""
import argparse
import csv
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys

from . import actions


FIELDS = ("incident_id", "type", "group", "start_ts", "end_ts")


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="action", required=True)
    record = commands.add_parser("record-server", help="record the identity of a vLLM server you started")
    record.add_argument("--pid", type=int, required=True)
    record.add_argument("--record", type=Path, required=True)
    stop = commands.add_parser("server-stop")
    stop.add_argument("--record", type=Path, required=True)
    disk = commands.add_parser("disk-fill")
    disk.add_argument("--scratch", type=Path, required=True)
    disk.add_argument("--bytes", type=int, required=True)
    disk.add_argument("--seconds", type=float, required=True)
    burst = commands.add_parser("burst")
    burst.add_argument("--data", type=Path, required=True)
    burst.add_argument("--start-s", type=int, required=True)
    burst.add_argument("--end-s", type=int, required=True)
    burst.add_argument("--compression", type=float, required=True)
    burst.add_argument("--multiplier", type=float, required=True)
    burst.add_argument("--replay-out", type=Path, required=True)
    for command in (stop, disk, burst):
        command.add_argument("--group", required=True)
        command.add_argument("--incident-id", required=True)
        command.add_argument("--truth-out", type=Path, required=True)
        command.add_argument("--i-am-sure", action="store_true", help="perform the planned local fault")
    return root


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.action == "record-server":
            identity = actions.process_identity(args.pid)
            with args.record.open("x", encoding="utf-8") as file:
                json.dump(asdict(identity), file)
            return 0
        if not args.group.strip() or not args.incident_id.strip():
            raise ValueError("incident ID and group cannot be empty")
        if args.action == "disk-fill" and (
                not 0 < args.bytes <= actions.MAX_SCRATCH_BYTES or not math.isfinite(args.seconds)
                or args.seconds <= 0):
            raise ValueError("disk fill needs positive hold time and a size at most 2 GB")
        if args.action == "burst" and (
                not math.isfinite(args.compression * args.multiplier) or args.compression <= 0
                or args.multiplier <= 1 or not 0 <= args.start_s < args.end_s <= 4060800):
            raise ValueError("burst needs a fit window, positive compression and multiplier above one")
        if not args.i_am_sure:
            print(f"DRY RUN: {args.action}; group={args.group}; truth={args.truth_out}")
            return 0
        if args.action == "server-stop" and not sys.stdin.isatty():
            raise ValueError("server stop needs an interactive recovery acknowledgement")
        with args.truth_out.open("x", encoding="utf-8", newline="") as file:
            rows = csv.writer(file)
            rows.writerow(FIELDS)
            file.flush()
            if args.action == "server-stop":
                record = actions.ProcessIdentity(**json.loads(args.record.read_text(encoding="utf-8")))
                start, end = actions.stop_server(
                    record, acknowledge=lambda: input("After verifying service recovery, press Enter: "))
            elif args.action == "disk-fill":
                start, end = actions.fill_scratch(args.scratch, args.bytes, args.seconds)
            else:
                start, end = actions.replay_burst(args.data, args.start_s, args.end_s, args.compression,
                                                  args.multiplier, args.group, args.replay_out)
            if not math.isfinite(start) or not math.isfinite(end) or end <= start:
                raise ValueError("invalid injection timestamps")
            rows.writerow((args.incident_id, args.action, args.group, start, end))
        print(f"Recorded Stage 9 ground truth: {args.truth_out}")
        return 0
    except (OSError, TypeError, ValueError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
