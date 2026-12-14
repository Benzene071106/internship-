"""Play saved FIT replay telemetry as paced, labelled JSONL operator frames."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import chain
import json
from math import ceil, isfinite
from pathlib import Path
from time import monotonic, sleep

import numpy as np

from twinpipe.outcomes import SLOs
from twinpipe.measurements import excluded, excluded_path


WINDOW_S = 10


def number(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def read_jsonl(path):
    if excluded_path(path):
        raise ValueError("Functional or invalid measurements cannot be replayed for analysis")
    with path.open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{line_number} must contain one object")
            if not excluded(row):
                yield row


def group_p95(values):
    return float(np.percentile(values, 95)) if values else None


def frames(events, requests, gateway_log, signals, group_names):
    start, = [event for event in events if event["type"] == "replay_start"]
    stop, = [event for event in events if event["type"] == "replay_stop"]
    details = start["details"]
    start_s, stop_s = number(start["ts"]), number(stop["ts"])
    speedup = number(details.get("compression"))
    if details.get("part") != "fit":
        raise ValueError("Operator playback requires FIT replay evidence")
    if start_s is None or stop_s is None or stop_s <= start_s or speedup is None or speedup <= 0:
        raise ValueError("Replay timestamps and compression must describe a finite positive interval")

    span = stop_s - start_s
    group_names = sorted(group_names)
    sent = defaultdict(Counter)
    by_trace = {}
    for request in requests:
        trace, group = request["trace_id"], request["group"]
        if trace in by_trace or group not in group_names or not trace.startswith("fit-"):
            raise ValueError("Unexpected group, replay trace prefix, or duplicate trace")
        at = number(request.get("sent_s"))
        by_trace[trace] = (group, at)
        if at is not None and 0 <= at < span:
            sent[int(at // WINDOW_S)][group] += 1

    latencies = defaultdict(lambda: defaultdict(lambda: ([], [])))
    matched = set()
    for row in gateway_log:
        trace = row.get("trace_id")
        if trace not in by_trace or str(row.get("probe", "0")) != "0":
            continue
        started, elapsed = number(row.get("ts_start")), number(row.get("e2e_s"))
        if started is None or elapsed is None or elapsed < 0 or not start_s <= started < stop_s:
            continue
        group, sent_at = by_trace[trace]
        if sent_at is None or row.get("group") != group or trace in matched:
            raise ValueError("The supplied gateway log does not pair uniquely with this replay")
        matched.add(trace)
        finished_at = started - start_s + elapsed
        if row.get("status") != "ok" or finished_at >= span:
            continue
        ttft, itl = latencies[int(finished_at // WINDOW_S)][group]
        ttft_s, itl_s = number(row.get("ttft_s")), number(row.get("itl_mean_s"))
        if ttft_s is not None and ttft_s >= 0:
            ttft.append(ttft_s * 1000)
        if itl_s is not None and itl_s >= 0:
            itl.append(itl_s * 1000)

    timeline = sorted(signals, key=lambda signal: signal["ts"])
    if any(number(signal["ts"]) is None for signal in timeline):
        raise ValueError("Operator signals require a finite Unix timestamp")
    signal_index = 0
    state = {}
    for i in range(ceil(span / WINDOW_S)):
        end = min((i + 1) * WINDOW_S, span)
        width = end - i * WINDOW_S
        while signal_index < len(timeline) and timeline[signal_index]["ts"] <= start_s + end:
            state.update(timeline[signal_index])
            signal_index += 1
        groups = {}
        for group in group_names:
            ttft, itl = latencies[i][group]
            groups[group] = {"req_s": sent[i][group] / width, "ttft_p95_ms": group_p95(ttft),
                             "itl_p95_ms": group_p95(itl), "kv_frac": state.get("group_kv", {}).get(group)}
        yield end, {"t": datetime.fromtimestamp(start_s + end, timezone.utc).isoformat().replace("+00:00", "Z"),
                    "source": "replay", "speedup": speedup, "window_s": width, "groups": groups,
                    "alerts": state.get("alerts", []), "gate": state.get("gate"),
                    "blame": state.get("blame"), "trend": state.get("trend")}


def emit(records, output, *, instant=False, clock=monotonic, wait=sleep):
    started = clock()
    for offset, frame in records:
        payload = json.dumps(frame, allow_nan=False, sort_keys=True)
        if not instant:
            wait(max(0.0, started + offset - clock()))
        output.write(payload + "\n")
        output.flush()


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="completed FIT replay directory")
    parser.add_argument("--gateway-log", type=Path, required=True, help="gateway JSONL covering this replay")
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--signals", type=Path, help="optional timestamped model and alert snapshots")
    parser.add_argument("--out", type=Path, default=Path("live/metrics.jsonl"))
    parser.add_argument("--instant", action="store_true", help="export frames without real-time pacing")
    args = parser.parse_args(argv)
    evidence = frames(list(read_jsonl(args.run / "events.jsonl")), read_jsonl(args.run / "requests.jsonl"),
                      read_jsonl(args.gateway_log), read_jsonl(args.signals) if args.signals else (),
                      SLOs.load(args.slos).targets)
    # Validate the input before creating a new playback stream.
    first = next(evidence)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as output:
        emit(chain((first,), evidence), output, instant=args.instant)


if __name__ == "__main__":
    main()
