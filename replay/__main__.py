import argparse
import asyncio
from pathlib import Path

import yaml

from .driver import run_replay
from .plan import describe, read_capacity, select


CONFIG = Path(__file__).resolve().parents[1] / "configs" / "burstgpt_split.yaml"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Plan or replay a verified BurstGPT trace window")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="estimate load from fit traffic offline")
    run = sub.add_parser("run", help="send open-loop traffic to the gateway")
    for command in (plan, run):
        command.add_argument("--data", type=Path, required=True)
        command.add_argument("--config", type=Path, default=CONFIG)
        command.add_argument("--part", choices=("fit", "heldout"), default="fit")
        command.add_argument("--start-s", type=int, required=True)
        command.add_argument("--end-s", type=int, required=True)
        command.add_argument("--compression", type=float, required=True)
    plan.add_argument("--capacity-csv", type=Path)
    run.add_argument("--gateway", required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--max-inflight", type=int, default=1024)
    run.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    if args.command == "plan" and args.part != "fit":
        parser.error("plan can only use fit data")
    try:
        config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
        arrivals, duration = select(args.data, config, args.part, args.start_s, args.end_s, args.compression)
        if args.command == "plan":
            describe(arrivals, duration, read_capacity(args.capacity_csv) if args.capacity_csv else None)
            return 0
        summary = asyncio.run(run_replay(arrivals, duration, args.gateway, args.out, part=args.part,
                                         max_inflight=args.max_inflight, seed=args.seed,
                                         trace_window={"start_s": args.start_s, "end_s": args.end_s,
                                                       "compression": args.compression}))
        print(f"Replay {'valid' if summary['valid'] else 'invalid'} | {args.out / 'summary.json'}")
        return 0 if summary["valid"] else 2
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
