"""Produce causal, timestamped operator signals for a captured FIT replay."""
from argparse import ArgumentParser
from bisect import bisect_right
from collections import defaultdict
import json
from math import ceil, isfinite
from pathlib import Path
import re
from statistics import quantiles

import yaml

from monitoring.render_rules import render
from twin.f4_trend import build_trend_payload
from twinpipe.contracts import Mechanism as SimulatorMechanism, TrafficMeta, TrafficRequest
from twinpipe.outcomes import SLOs
from twinpipe.measurements import excluded, excluded_path


WINDOW_S = 10


def read_rows(path):
    if excluded_path(path):
        raise ValueError("Functional or invalid measurements cannot be used for signals")
    with path.open(encoding="utf-8") as file:
        return [row for line in file if line.strip() and not excluded(row := json.loads(line))]


def number(value):
    return value if type(value) in (int, float) and isfinite(value) and value >= 0 else None


def rules_for(slos, compression):
    for group in render(slos, compression)["groups"]:
        for rule in group["rules"]:
            # A playback shows the error-budget rules only. The others need evidence that a playback file does not have.
            if not rule.get("alert", "").endswith("Burn"):
                continue
            expr = rule["expr"]
            metric, = set(re.findall(r"gateway_(ttft|itl)_seconds_bucket", expr))
            long, _, short, _ = re.findall(r"\[(\d+)s\]", expr)
            limit, = set(re.findall(r"> ([0-9.]+)", expr))
            labels = rule["labels"]
            yield (rule["alert"], labels["group"], labels["severity"], metric, int(long), int(short), float(limit))


def evaluate_burn_alerts(rules, rates_for):
    alerts, known = [], False
    for name, group, level, metric, long, short, limit in rules:
        rates = rates_for(group, metric, long, short)
        if rates is None or any(rate is None for rate in rates):
            continue
        known = True
        if all(rate > limit for rate in rates):
            alerts.append({"name": name, "group": group, "level": level})
    return alerts if known else None


def trend_for(series, targets, window_s, trend=build_trend_payload):
    active = {group: tuple(rows) for group, rows in series.items() if rows}
    if not active:
        return None
    ttft_targets = {group: target["ttft_p95_s"] for group, target in targets.items()}
    prediction = trend(active, ttft_targets, window_s=window_s)["trend"]
    if "per_group" in prediction:
        prediction = {**prediction, "per_group": {
            group: prediction["per_group"].get(group) if group in active else None for group in targets}}
    return prediction


def window_models(gate, blame, carried, arrivals, width):
    return (gate(carried, width) if gate and carried else None,
            blame(arrivals, width) if blame and arrivals else None)


def p95(values):
    return quantiles(values, n=20, method="inclusive")[-1] if len(values) > 1 else values[0]


def peak_load(intervals, end):
    events = [(max(0.0, start), 1) for start, _ in intervals]
    events.extend((finish, -1) for _, finish in intervals if finish is not None and finish < end)
    peak = active = 0
    for _, delta in sorted(events):
        active += delta
        peak = max(active, peak)
    return peak


def build_signals(events, requests, telemetry, slos, *, gate=None, blame=None, trend=build_trend_payload):
    start, = [e for e in events if e["type"] == "replay_start"]
    stop, = [e for e in events if e["type"] == "replay_stop"]
    if start["details"].get("part") != "fit":
        raise ValueError("Signals require captured FIT replay evidence")
    speed = start["details"]["compression"]
    begin, span = start["ts"], stop["ts"] - start["ts"]
    if not isfinite(begin) or not isfinite(span) or span <= 0:
        raise ValueError("Replay interval must be finite and positive")
    rules = tuple(rules_for(slos, speed))
    targets = slos["targets"]
    matched, arrivals = {}, []
    for item in requests:
        at, elapsed = number(item.get("sent_s")), number(item.get("e2e_s"))
        trace = item["trace_id"]
        if trace in matched:
            raise ValueError("duplicate replay trace")
        matched[trace] = item
        if at is not None and at < span:
            arrivals.append((at, at + elapsed if elapsed is not None else None, item))
    arrivals.sort(key=lambda item: item[0])
    seen, observed = set(), []
    for row in telemetry:
        trace = row.get("trace_id")
        if trace not in matched or str(row.get("probe", "0")) != "0":
            continue
        started, elapsed = number(row.get("ts_start")), number(row.get("e2e_s"))
        if started is None or elapsed is None or not begin <= started < begin + span:
            continue
        if row["group"] != matched[trace]["group"] or trace in seen:
            raise ValueError("gateway evidence does not pair uniquely with the replay")
        seen.add(trace)
        at = started - begin + elapsed
        if row.get("status") == "ok" and at < span:
            observed.append((at, row))
    observed.sort(key=lambda item: item[0])
    latency_history, series = defaultdict(list), defaultdict(list)
    result, cursor, next_arrival, inflight = [], 0, 0, []
    for i in range(ceil(span / WINDOW_S)):
        left, right = i * WINDOW_S, min((i + 1) * WINDOW_S, span)
        completions = defaultdict(lambda: defaultdict(list))
        while cursor < len(observed) and observed[cursor][0] < right:
            at, row = observed[cursor]
            cursor += 1
            for metric, field in (("ttft", "ttft_s"), ("itl", "itl_mean_s")):
                if (value := number(row.get(field))) is not None:
                    completions[row["group"]][metric].append(value)
                    latency_history[row["group"], metric].append((at, value))
        def rates_for(group, metric, long, short):
            # A short recording cannot say whether a longer burn window fired.
            if right < long:
                return None
            history = latency_history[group, metric]
            edge = targets[group][f"{metric}_p95_s"]
            windows = [history[bisect_right(history, (right - seconds, float("inf"))):]
                       for seconds in (long, short)]
            return [sum(value > edge for _, value in rows) / len(rows) if rows else None
                    for rows in windows]

        inflight = [entry for entry in inflight if entry[1] is None or entry[1] > left]
        current = []
        while next_arrival < len(arrivals) and arrivals[next_arrival][0] < right:
            at, finish, item = arrivals[next_arrival]
            next_arrival += 1
            current.append((at - left, item))
            inflight.append((at, finish, item))
        carried = [(max(left, at) - left, finish - left if finish is not None and finish < right else None, item)
                   for at, finish, item in inflight]
        counts = defaultdict(int)
        for _, row in current:
            counts[row["group"]] += 1
        for group in targets:
            data = completions[group]
            if data["ttft"] and data["itl"]:
                series[group].append({"t_s": right, "req_per_s": counts[group] / (right - left),
                                      "ttft_p95_s": p95(data["ttft"]), "itl_p95_s": p95(data["itl"])})

        verdict, attribution = window_models(gate, blame, carried, current, right - left)
        result.append({"ts": begin + right, "source": "replay",
                       "alerts": evaluate_burn_alerts(rules, rates_for),
                       "gate": verdict, "blame": attribution,
                       "trend": trend_for(series, targets, WINDOW_S, trend),
                       "group_kv": dict.fromkeys(targets)})
    return result


MAX_MODELED_LIVE_REQUESTS = 1024


def live_models(groups, concurrency, width, gate, blame):
    """Score exact shape counts; F3 models uniform arrivals inside the observed window."""
    if any(row["shape_mix"] is None and row["req_s"] != 0 for row in groups.values()):
        return None, None
    by_shape = [(group, shape) for group, row in groups.items() for shape in row["shape_mix"] or ()]
    if not by_shape:
        return None, None
    if gate is None or not concurrency:
        verdict = {"last_verdict": "UNKNOWN", "reason": ("live F2 model configuration is unavailable"
                   if gate is None else "no positive live concurrency sample")}
    else:
        cohort = [(None, None, {"group": group, "prompt_tokens": shape["prompt_tokens"],
                                "requested_output_tokens": shape["max_tokens"]}) for group, shape in by_shape]
        verdict = gate(cohort, width, concurrency=concurrency)
    total = sum(shape["completed"] for _, shape in by_shape)
    if blame is None or total > MAX_MODELED_LIVE_REQUESTS:
        return verdict, None
    # Each shape's count and group are observed. Individual arrival times
    # are unavailable in /metrics and are spread evenly as a model input.
    arrivals = [
        ((index + 0.5) * width / shape["completed"],
         {"trace_id": f"live-{series_index}-{index}", "group": group, "prompt_tokens": shape["prompt_tokens"],
          "requested_output_tokens": shape["max_tokens"]})
        for series_index, (group, shape) in enumerate(by_shape) for index in range(shape["completed"])
    ]
    try:
        return verdict, blame(arrivals, width)
    except (TypeError, ValueError, KeyError, RuntimeError, ArithmeticError):
        return verdict, None


def model_callbacks(args, slos):
    gate = blame = None
    if args.f2_serving:
        from twinloop.audit import SQLiteAuditStore
        from twinloop.f2_preflight import evaluate, load_predictor
        from twinloop.mechanism import Mechanism

        review = json.loads(args.f2_serving.read_text(encoding="utf-8"))
        mechanism = Mechanism.from_config(review["reviewed"])
        store = SQLiteAuditStore(args.audit)
        cached = {}

        def load(lock):
            key = json.dumps(lock, sort_keys=True)
            if key not in cached:
                cached[key] = load_predictor(lock)
            return cached[key]

        def gate(rows, width, *, concurrency=None):
            shapes = {(row.get("prompt_tokens"), row.get("requested_output_tokens")) for _, _, row in rows}
            if len(shapes) != 1 or None in next(iter(shapes)):
                return {"last_verdict": "UNKNOWN", "reason": "F2 requires one observed request shape"}
            if concurrency is None:
                concurrency = peak_load([(at, finish) for at, finish, _ in rows], width)
            results = [evaluate({"shape": list(next(iter(shapes))), "concurrency": concurrency,
                                 "group": group, "serving": review["observed"]},
                                mechanism=mechanism, slo_path=args.slos, gate_path=args.gate,
                                lock_path=args.lock, audit=store, model_loader=load)
                       for group in sorted({row["group"] for _, _, row in rows})]
            chosen = min(results, key=lambda row: ("BLOCK", "RISKY", "UNKNOWN", "PASS").index(row["verdict"]))
            return {"last_verdict": chosen["verdict"], "reason": chosen["reason"]}

    if args.f3_engine:
        from enginesim import Engine
        from twinloop.f3_incident import Logged, explain

        settings = json.loads(args.f3_engine.read_text(encoding="utf-8"))
        engine = Engine(**{key: settings[key] for key in ("kv_tokens", "max_num_seqs", "batch_tokens")})
        limits = {g: v["ttft_p95_s"] for g, v in slos["targets"].items()}

        def blame(rows, width):
            """Shares of the delay of the group furthest over its target; None when nobody is."""
            if any(number(row.get(field)) is None or row[field] <= 0 for _, row in rows
                   for field in ("prompt_tokens", "requested_output_tokens")):
                return None
            victims = explain([Logged(row["group"], at, row["prompt_tokens"], row["requested_output_tokens"])
                               for at, row in rows], limits, engine)["victims"]
            late = {g: v["modeled_ttft_p95_s"] / v["target_s"] for g, v in victims.items() if v["answer"] != "OK"}
            if not late:
                return None
            group = max(late, key=late.get)
            parts = {g: max(0.0, s) for g, s in ({group: victims[group]["own_s"]} | victims[group]["rise_s"]).items()}
            return {g: s / sum(parts.values()) for g, s in parts.items()}
    elif args.f3_mechanism:
        from twinloop.f3_blame import explain_replay

        model = SimulatorMechanism.model_validate_json(args.f3_mechanism.read_text(encoding="utf-8"))
        targets = SLOs(slos["window_s"], {g: v["ttft_p95_s"] for g, v in slos["targets"].items()})

        def blame(rows, width):
            if any(number(row.get(field)) is None or row[field] <= 0 for _, row in rows
                   for field in ("prompt_tokens", "requested_output_tokens")):
                return None
            requests = [TrafficRequest(req_id=row["trace_id"], ts=at, tenant=row["group"], workload="",
                                       prompt_tokens=row["prompt_tokens"], max_tokens=row["requested_output_tokens"])
                        for at, row in rows]
            meta = TrafficMeta(name="replay-window", duration_s=width, source="imported", n_requests=len(requests))
            result = explain_replay(model, meta, requests, targets)
            shares, total = result["shares_s"], result["excess_s"]
            if shares is None or total <= 0:
                return None
            return {group: value / total for group, value in shares.items()}

    return gate, blame


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--gateway-log", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--f2-serving", type=Path)
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--gate", type=Path, default=Path("configs/f1_gate_state.json"))
    parser.add_argument("--lock", type=Path, default=Path("configs/f1_deployment_lock.json"))
    parser.add_argument("--f3-mechanism", type=Path)
    parser.add_argument("--f3-engine", type=Path, help="server settings for F3 v4, used instead of --f3-mechanism")
    args = parser.parse_args(argv)
    if args.f2_serving and not args.audit:
        parser.error("--f2-serving requires --audit")
    slos = yaml.safe_load(args.slos.read_text(encoding="utf-8"))
    gate, blame = model_callbacks(args, slos)
    rows = build_signals(read_rows(args.run / "events.jsonl"), read_rows(args.run / "requests.jsonl"),
                         read_rows(args.gateway_log), slos, gate=gate, blame=blame)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
