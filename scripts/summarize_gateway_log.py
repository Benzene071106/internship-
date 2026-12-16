import argparse
from collections import defaultdict
import json
from pathlib import Path


BASELINE_ROWS = 2160


def summarize(path):
    blocks = {policy: defaultdict(list) for policy in ("baseline", "burst-cap")}
    count = 0
    with path.open(encoding="utf-8") as stream:
        for count, line in enumerate(stream, 1):
            row = json.loads(line)
            policy = "baseline" if count <= BASELINE_ROWS else "burst-cap"
            successful = blocks[policy][row["group"]]
            if row["http_code"] == 200:
                successful.append(row)
    if count <= BASELINE_ROWS:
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
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(args.log), indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
