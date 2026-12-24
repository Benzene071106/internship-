"""How right is the Gateway's late warning on real traffic? Reads request logs written with `late_warning` on.

Scored as F4 v4 is in docs/f4_v4.md: only the first wave of each burst counts. Over all requests any rule looks 99% right.

  python -m forecast.burst_log logs/gateway.jsonl [more logs] --target 3
"""
from argparse import ArgumentParser
import json
from pathlib import Path

import numpy as np

from forecast import burst


def outcomes(rows, target: float):
    """(arrival, TTFT, expected wait, number left out). A request that gave up before the target without a first token is
    left out: it may or may not have been late."""
    known = sorted((row for row in rows if row["ttft_s"] is not None or row["e2e_s"] > target), key=lambda row: row["ts_start"])
    columns = (np.array([np.nan if row[key] is None else row[key] for row in known], float)
               for key in ("ts_start", "ttft_s", "expected_wait_s"))
    return *columns, len(rows) - len(known)


def report(paths, target: float) -> dict:
    """One Gateway process at a time: each counts only its own requests."""
    rows = [json.loads(line) for path in paths for line in Path(path).read_text(encoding="utf-8").splitlines()]
    flagged = [row for row in rows if row.get("expected_wait_s") is not None]
    if not flagged:
        raise ValueError("no expected_wait_s in these logs: turn late_warning on in gateway.yaml first")
    if any(row.get("refused_late") for row in flagged):
        raise ValueError("requests were refused, so nobody knows if they would have been late: score a log with refuse: false")
    arrival, ttft, wait, unknown = outcomes(flagged, target)
    result = burst.total([burst.score((arrival, ttft, None), wait > target, target)])
    return {**result, "unknown": unknown, "without_flag": len(rows) - len(flagged)}


def main(argv=None):
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", type=Path, nargs="+")
    parser.add_argument("--target", type=float, default=3.0, help="target_s of the late_warning setting")
    args = parser.parse_args(argv)
    print(json.dumps(report(args.logs, args.target), indent=1))


if __name__ == "__main__":
    main()
