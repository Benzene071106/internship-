"""Summarize existing gateway JSONL by UTC day and X-Group tenant."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway.quota import load_rows, tokens


def report(log, out, *, label="Gateway request log"):
    totals = defaultdict(Counter)
    rows, bad = load_rows(log)
    if bad:
        print(f"usage_report: skipped {len(bad)} unreadable log lines: {bad[:10]}", file=sys.stderr)
    for row in rows:
        date = datetime.fromtimestamp(row["ts_start"], timezone.utc).date().isoformat()
        entry = totals[date, row["group"]]
        entry.update(requests=1, tokens=tokens(row), http_429=int(row.get("http_code") == 429))
    out.mkdir(parents=True, exist_ok=True)
    header = ("utc_date", "tenant", "requests", "tokens", "http_429", "source")
    rows = [(date, tenant, *(counts[k] for k in header[2:-1]), label) for (date, tenant), counts in sorted(totals.items())]
    with (out / "usage.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)
    lines = [f"# Daily tenant usage ({label})", "", "| " + " | ".join(header) + " |",
             "|---|---|---:|---:|---:|---|"]
    lines.extend("| " + " | ".join(str(value).replace("|", "&#124;") for value in row) + " |" for row in rows)
    (out / "usage.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mock", action="store_true", help="label a CPU mock source")
    args = parser.parse_args()
    report(args.log, args.out, label="mock backend, CPU" if args.mock else "Gateway request log")
