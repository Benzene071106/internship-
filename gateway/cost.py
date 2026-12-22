"""Share GPU time and its cost between tenants, from the gateway's request log.

    python -m gateway.cost requests.jsonl --rate 250 --currency INR --out out/cost

At every moment the GPU's time is split equally between the requests in flight on it. Time with nothing in flight
belongs to no tenant and is reported as idle. The rate is yours to supply: the price of one GPU-hour.
"""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from .quota import load_rows

# Refused before they reached the GPU.
REFUSED = {400, 401, 403, 404, 413, 429}
HEADER = ("period_start", "tenant", "requests", "prompt_tokens", "output_tokens", "gpu_seconds", "share_of_busy", "cost")


def period_start(ts, period):
    """Midnight UTC of the day, or of the Monday that starts the week."""
    day = datetime.fromtimestamp(ts, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday() if period == "week" else 0)


def boundaries(start, end, period):
    step = timedelta(days=7 if period == "week" else 1)
    at = period_start(start, period) + step
    while at.timestamp() < end:
        yield at.timestamp()
        at += step


def share(rows, period="week"):
    """Return (GPU seconds by (period, tenant), busy GPU seconds by period)."""
    seconds, busy = Counter(), Counter()
    by_gpu = defaultdict(list)
    for row in rows:
        duration = row.get("e2e_s")
        if row.get("http_code") not in REFUSED and isinstance(duration, (int, float)) and duration > 0:
            by_gpu[row.get("replica")].append((row["ts_start"], row["ts_start"] + duration, row["group"]))
    for spans in by_gpu.values():
        events = [event for start, end, tenant in spans for event in ((start, 1, tenant), (end, -1, tenant))]
        first, last = min(start for start, _, _ in spans), max(end for _, end, _ in spans)
        events += [(at, 0, None) for at in boundaries(first, last, period)]
        events.sort(key=lambda event: event[:2])
        active, previous = Counter(), first
        for at, change, tenant in events:
            total = sum(active.values())
            if total and at > previous:
                key = period_start(previous, period)
                busy[key] += at - previous
                for name, count in active.items():
                    seconds[key, name] += (at - previous) * count / total
            previous = at
            if tenant is not None:
                active[tenant] += change
                if not active[tenant]:
                    del active[tenant]
    return seconds, busy


def report(rows, rate, period="week"):
    seconds, busy = share(rows, period)
    counts = defaultdict(Counter)
    for row in rows:
        if row.get("http_code") not in REFUSED:
            counts[period_start(row["ts_start"], period), row["group"]].update(
                requests=1, prompt=row.get("prompt_tokens") or 0, output=row.get("output_tokens") or 0)
    return [(key[0].date().isoformat(), key[1], counts[key]["requests"], counts[key]["prompt"], counts[key]["output"],
             round(seconds[key], 3), round(seconds[key] / busy[key[0]], 4) if busy[key[0]] else 0.0,
             round(seconds[key] / 3600 * rate, 2))
            for key in sorted(set(seconds) | set(counts))], busy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("logs", type=Path, nargs="+", metavar="LOG", help="request log, or one file for each day")
    parser.add_argument("--rate", type=float, required=True, help="price of one GPU-hour")
    parser.add_argument("--currency", required=True)
    parser.add_argument("--period", choices=("day", "week"), default="week")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.rate >= 0:
        parser.error("--rate must not be negative")
    rows, bad = [], 0
    for log in args.logs:
        good, unreadable = load_rows(log)
        rows, bad = rows + good, bad + len(unreadable)
    if bad:
        print(f"cost: skipped {bad} unreadable log lines", file=sys.stderr)
    table, busy = report(rows, args.rate, args.period)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "cost.csv").open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([HEADER, *table])
    lines = [f"# GPU cost by tenant and {args.period}", "",
             f"Rate: {args.rate:g} {args.currency} per GPU-hour, supplied by the person who ran this report. GPU time is split "
             "equally between the requests in flight at each moment. Idle time is not charged to anyone.", "",
             "| " + " | ".join(HEADER) + " |", "|---|---|" + "---:|" * (len(HEADER) - 2)]
    lines += ["| " + " | ".join(str(value).replace("|", "&#124;") for value in row) + " |" for row in table]
    lines += ["", "Busy GPU seconds: " + ("; ".join(f"{key.date()}: {value:.1f}" for key, value in sorted(busy.items())) or "none")]
    (args.out / "cost.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
