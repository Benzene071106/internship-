"""Which false warnings of a test were really false? A warning counts as false if nothing happens within two minutes, but a
recording can end before that. Cause and fix: docs/f4_stall_alarm.md. It decides nothing: frozen verdicts stay.

  python -m forecast.settled --trouble DIR     # the folder of forecast.trouble
  python -m forecast.settled --round2 DIR      # the folder of forecast.round2
  python -m forecast.settled --go-on           # SIMULATED: the busy stall episode of forecast.trouble, recorded five minutes longer
"""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path
import random

from forecast import core, evaluate, round2, trouble, v5
from forecast.trouble import SOON_S, TARGET_S

BUSY_STALL = 11


def split(world, rule) -> dict[str, list[float]]:
    """right: trouble came within two minutes. false: it did not. open: the recording ended before anyone could know."""
    t, kv = world.series.t, world.series.kv
    trouble_at = [*t[core.onsets(world.breach(TARGET_S))].tolist(), *t[kv >= 0.95].tolist()]
    out = {"right": [], "false": [], "open": []}
    for start in trouble.warning_starts(zip(t.tolist(), kv.tolist()), rule):
        known = "right" if any(start <= at <= start + SOON_S for at in trouble_at) else "false" if start + SOON_S <= t[-1] else "open"
        out[known].append(start)
    return out


def table(cases, worlds) -> dict:
    """rule -> kind -> how many warnings were right, false and open"""
    return {name: {kind: {key: sum(len(split(worlds[number], rule)[key]) for number, case in enumerate(cases) if case.kind == kind)
                          for key in ("right", "false", "open")} for kind in dict.fromkeys(case.kind for case in cases)}
            for name, rule in v5.RULES.items()}


def go_on(seed: int, engine, seconds: float = 600.0):
    """The busy stall episode, with the same load for longer."""
    rng, (_, shape, rate) = random.Random(seed), trouble.EPISODES[BUSY_STALL]
    rows = trouble.requests(BUSY_STALL)
    for size, speed in ((trouble.CHAT, trouble.CHAT_RATE), (shape, rate)):
        at = trouble.SECONDS
        while (at := at + rng.expovariate(speed)) < seconds:
            rows.append((at, *size))
    return v5.come_late(trouble.with_stall(sorted(rows), (trouble.STALL_AT, trouble.STALL_S), seconds, engine), seed)


def main(argv=None) -> int:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--trouble", type=Path, metavar="DIR")
    action.add_argument("--round2", type=Path, metavar="DIR")
    action.add_argument("--go-on", action="store_true")
    args = parser.parse_args(argv)
    if args.go_on:
        print("| Server | Runs with a v6 warning between the stall and 300 s | Cache full within two minutes of it |\n|---|---:|---:|")
        for name, speed in v5.SERVERS.items():
            first = [[(key, at) for key, starts in split(go_on(seed, evaluate.engine(*speed)), v5.OnTime).items() for at in starts
                      if trouble.STALL_AT + trouble.STALL_S < at <= trouble.SECONDS + 1] for seed in range(40)]
            print(f"| {name} | {sum(map(bool, first))} of 40 | {sum(any(key == 'right' for key, _ in one) for one in first)} |")
        return 0
    cases = trouble.first_round() if args.trouble else round2.read()
    print(json.dumps(table(cases, trouble.measured(args.trouble or args.round2, cases)), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
