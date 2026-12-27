import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.quota import load_rows


def summarize(path, flood=300):
    if flood < 1:
        raise ValueError("flood must be positive")
    baseline_rows = 3 * (120 + 2 * flood)
    blocks = {policy: defaultdict(list) for policy in ("baseline", "burst-cap")}
    rows, bad = load_rows(path, require_ts=False)
    total = len(rows) + len(bad)
    if bad and bad != [total]:
        # Rows are split into policies by position, so a damaged line in the middle would shift them.
        raise ValueError(f"unreadable gateway log lines before the end: {bad[:10]}")
    if bad:
        print(f"summarize_gateway_log: ignored a truncated last line ({total})", file=sys.stderr)
    count = len(rows)
    for number, row in enumerate(rows, 1):
        policy = "baseline" if number <= baseline_rows else "burst-cap"
        successful = blocks[policy][row["group"]]
        if row.get("http_code") == 200:
            successful.append(row)
    if count <= baseline_rows:
        raise ValueError("gateway log has no burst-cap block")

    summary = {}
    for policy, groups in blocks.items():
        summary[policy] = {}
        for group, rows in groups.items():
            metrics = {"n_ok": len(rows)}
            for key in ("ttft_s", "itl_mean_s", "e2e_s"):
                values = sorted(row[key] for row in rows if row.get(key) is not None)
                p50 = values[len(values) // 2] if values else None
                metrics[key] = {"p50": p50}
                if key != "itl_mean_s":
                    p95 = values[len(values) * 95 // 100] if values else None
                    metrics[key]["p95"] = p95
            summary[policy][group] = metrics
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path)
    parser.add_argument("--flood", type=int, default=300, help="CSE offered requests/s (default: 300)")
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(args.log, args.flood), indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
