"""Write live operator frames from independent Prometheus endpoint scrapes."""
from argparse import ArgumentParser
import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from math import inf, isfinite
from pathlib import Path
from time import time
from urllib.parse import urlsplit

import aiohttp
from prometheus_client.parser import text_string_to_metric_families
import yaml

from forecast.core import Watcher
from live.signals import evaluate_burn_alerts, live_models, model_callbacks, rules_for, trend_for


KV_METRICS = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc")
TREND_WINDOWS = 60
RESTART_METRICS = ("process_start_time_seconds", "gateway_requests_created",
                   "gateway_ttft_seconds_created", "gateway_itl_seconds_created",
                   "gateway_completed_requests_created", "gateway_request_shapes_created")


@dataclass(frozen=True)
class Snapshot:
    tick: float
    epoch: float
    gateway: dict | None
    vllm: dict | None


def parse_metrics(text, now, max_age):
    metrics = defaultdict(dict)
    found = False
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            found = True
            if sample.timestamp is not None and abs(now - float(sample.timestamp)) > max_age:
                return None
            if isfinite(sample.value) and sample.value >= 0:
                metrics[sample.name][tuple(sorted(sample.labels.items()))] = sample.value
    return metrics if found else None


def series(metrics, name, **match):
    if metrics is None:
        return {}
    return {labels: value for labels, value in metrics.get(name, {}).items()
            if all(dict(labels).get(key) == expected for key, expected in match.items())}


def delta(before, after):
    if not before or before.keys() != after.keys() or any(after[key] < value for key, value in before.items()):
        return None
    return {key: after[key] - value for key, value in before.items()}


def restarted(before, after):
    for name in RESTART_METRICS:
        old, new = series(before, name), series(after, name)
        if any(old[key] != new[key] for key in old.keys() & new.keys()):
            return True
    return False


def completed_shapes(before, after, group):
    completed_name = "gateway_completed_requests_total"
    shape_name = "gateway_request_shapes_total"
    labels = {"group": group, "probe": "0"}
    total = delta(series(before, completed_name, **labels), series(after, completed_name, **labels))
    if total is None:
        return None, None
    value = sum(total.values())
    if not float(value).is_integer():
        return None, None
    count = int(value)
    if not count:
        return 0, []
    old, new = series(before, shape_name, **labels), series(after, shape_name, **labels)
    # The total counter baselines the group, so a new shape label starts at
    # zero. Any missing/discarded shape must still reconcile to the total.
    if old.keys() - new.keys() or any(new[key] < value for key, value in old.items()):
        return count, None
    shapes = []
    for key, value in new.items():
        added = value - old.get(key, 0)
        if not added:
            continue
        label = dict(key).get("shape", "")
        parts = label.split(":")
        if not float(added).is_integer() or len(parts) != 2 or not all(part.isascii() and part.isdecimal() for part in parts):
            return count, None
        prompt, maximum = map(int, parts)
        if not (prompt > 0 and maximum > 0):
            return count, None
        shapes.append({"prompt_tokens": prompt, "max_tokens": maximum, "completed": int(added)})
    if sum(shape["completed"] for shape in shapes) != count:
        return count, None
    return count, sorted(shapes, key=lambda shape: (shape["prompt_tokens"], shape["max_tokens"]))


def histogram(before, after, metric, group):
    name = f"gateway_{metric}_seconds_bucket"
    labels = {"group": group, "probe": "0"}
    difference = delta(series(before, name, **labels), series(after, name, **labels))
    if not difference:
        return None
    try:
        buckets = {float(dict(key)["le"]): value for key, value in difference.items()}
    except (KeyError, ValueError):
        return None
    if any(not (edge == inf or isfinite(edge) and edge >= 0) for edge in buckets):
        return None
    totals = list(value for _, value in sorted(buckets.items()))
    if (len(buckets) < 2 or len(buckets) != len(difference) or inf not in buckets or
            any(a > b for a, b in zip(totals, totals[1:]))):
        return None
    return buckets


def quantile_ms(buckets):
    if not buckets or not buckets[inf]:
        return None
    target = 0.95 * buckets[inf]
    lower, count = 0.0, 0.0
    for edge, seen in sorted(buckets.items()):
        if seen >= target:
            if edge == inf:
                return lower * 1000
            return (lower + (edge - lower) * (target - count) / (seen - count)) * 1000
        lower, count = edge, seen


def group_seen(metrics, group):
    """True if any gateway series in this scrape carries the group label."""
    if metrics is None:
        return False
    return any(dict(labels).get("group") == group
               for name, values in metrics.items() if name.startswith("gateway_") for labels in values)


def group_kv(metrics, group):
    for name in KV_METRICS:
        readings = series(metrics, name, group=group)
        if readings:
            # Multiple engines report their own allocation fractions. Capacity
            # weights are absent, so only an unambiguous group value is usable.
            if len(readings) == 1:
                value, = readings.values()
                return value if value <= 1 else None
            return None
    return None


def fullest_kv(metrics):
    """The KV cache of the fullest engine, whoever its requests belong to."""
    for name in KV_METRICS:
        readings = [value for value in series(metrics, name).values() if value <= 1]
        if readings:
            return max(readings)
    return None


class LiveFrames:
    def __init__(self, slos, window, *, compression=1, gate=None, blame=None):
        self.targets = slos["targets"]
        self.window = window
        self.origin = None
        self.gate = gate
        self.blame = blame
        self.rules = tuple(rules_for(slos, compression))
        self.history = deque()
        self.horizon = max((rule[4] for rule in self.rules), default=0)
        self.watcher = Watcher()
        self.forecast = {group: deque(maxlen=TREND_WINDOWS) for group in self.targets}

    def burn_fraction(self, group, metric, now, seconds):
        cutoff = now - seconds
        if not self.history or self.history[0][0] > cutoff:
            return None
        violations = total = 0
        for start, counts in reversed(self.history):
            data = counts.get((group, metric))
            if data is None:
                return None
            bad, seen = data
            violations += bad
            total += seen
            if start <= cutoff:
                return violations / total if total else None
        return None

    def frame(self, previous, current, *, include_blame=True):
        if self.origin is None:
            self.origin = previous.tick
        width = current.tick - previous.tick
        gap = not 0 < width <= 1.5 * self.window
        before, after = previous.gateway, current.gateway
        gateway_ready = not gap and before is not None and after is not None and not restarted(before, after)
        vllm_ready = current.vllm is not None
        groups, counts = {}, {}
        for group, targets in sorted(self.targets.items()):
            rate = count = shape_mix = None
            latencies = dict.fromkeys(("ttft", "itl"))
            if gateway_ready:
                name = "gateway_requests_total"
                values = delta(series(before, name, group=group, probe="0"),
                               series(after, name, group=group, probe="0"))
                if values is not None:
                    rate = sum(values.values()) / width
                count, shape_mix = completed_shapes(before, after, group)
                if not group_seen(before, group) and not group_seen(after, group):
                    # A configured group the gateway has never served is idle, not unknown.
                    # Without this, one quiet SLO group blanks live F2 and F3 for everyone.
                    rate, count, shape_mix = 0.0, 0, []
                for metric in latencies:
                    buckets = histogram(before, after, metric, group)
                    latencies[metric] = quantile_ms(buckets)
                    edge = targets.get(f"{metric}_p95_s")
                    if buckets and edge in buckets:
                        counts[group, metric] = (buckets[inf] - buckets[edge], buckets[inf])
            inflight = series(after, "gateway_inflight_by_probe", group=group, probe="0") if gateway_ready else {}
            concurrency = sum(inflight.values()) if inflight else None
            groups[group] = {"req_s": rate, "ttft_p95_ms": latencies["ttft"], "itl_p95_ms": latencies["itl"],
                             "completed": count, "shape_mix": shape_mix, "concurrency": concurrency,
                             "kv_frac": group_kv(current.vllm, group) if vllm_ready else None}
            if None in (rate, latencies["ttft"], latencies["itl"]):
                self.forecast[group].clear()
            else:
                self.forecast[group].append({"t_s": current.tick - self.origin, "req_per_s": rate,
                                              "ttft_p95_s": latencies["ttft"] / 1000,
                                              "itl_p95_s": latencies["itl"] / 1000})
        self.history.append((previous.tick, counts))
        while len(self.history) > 1 and self.history[1][0] <= current.tick - self.horizon:
            self.history.popleft()
        alerts = evaluate_burn_alerts(self.rules, lambda g, m, long, short: [
            self.burn_fraction(g, m, current.tick, seconds) for seconds in (long, short)])
        gauges = series(after, "gateway_inflight_by_probe", probe="0") if gateway_ready else {}
        concurrency = sum(gauges.values()) if gauges else None
        if concurrency is not None:
            concurrency = int(concurrency) if float(concurrency).is_integer() else None
        gate, blame = live_models(groups, concurrency, width, self.gate, self.blame if include_blame else None)
        early = self.watcher.observe(current.tick, fullest_kv(current.vllm))
        if early is not None:
            early["evidence"] = "simulation only, failed on new traffic"  # until J3 has measured it on the GPU (docs/f4_v3.md)
        return {"t": datetime.fromtimestamp(current.epoch, timezone.utc).isoformat().replace("+00:00", "Z"),
                "source": "live", "speedup": 1, "window_s": width, "stale": not (gateway_ready and vllm_ready),
                "groups": groups, "alerts": alerts, "gate": gate, "blame": blame,
                "blame_basis": "modeled uniform arrivals from completed shape counts" if blame is not None else None,
                "trend": trend_for(self.forecast, self.targets, self.window), "forecast": early}


async def scrape(client, base, max_age):
    try:
        async with client.get(base.rstrip("/") + "/metrics", allow_redirects=False) as response:
            if response.status != 200:
                return None
            return parse_metrics(await response.text(), time(), max_age)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None


class WindowBlame:
    def __init__(self, blame, window):
        self.blame = blame
        self.timeout = window / 2
        self.pending = None

    async def apply(self, frame):
        if self.blame is None:
            return
        if self.pending is not None and not self.pending.done():
            return
        self.pending = asyncio.create_task(asyncio.to_thread(
            live_models, frame["groups"], None, frame["window_s"], None, self.blame))
        try:
            _, blame = await asyncio.wait_for(asyncio.shield(self.pending), self.timeout)
        except TimeoutError:
            # The late result belongs to this window. It must never appear on a later frame.
            return
        if blame is not None:
            frame["blame"] = blame
            frame["blame_basis"] = "modeled uniform arrivals from completed shape counts"


async def collect(gateway, vllm, output, slos, window, frames=None, *, gate=None, blame=None):
    loop = asyncio.get_running_loop()
    model = LiveFrames(slos, window, gate=gate, blame=blame)
    attribution = WindowBlame(blame, window)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=min(5, window / 2))) as client:
        async def snapshot():
            tick, epoch = loop.time(), time()
            readings = await asyncio.gather(scrape(client, gateway, window), scrape(client, vllm, window))
            return Snapshot(tick, epoch, *readings)

        previous = await snapshot()
        deadline = previous.tick + window
        emitted = 0
        while frames is None or emitted < frames:
            await asyncio.sleep(max(0, deadline - loop.time()))
            current = await snapshot()
            frame = model.frame(previous, current, include_blame=False)
            await attribution.apply(frame)
            output.write(json.dumps(frame, allow_nan=False, sort_keys=True) + "\n")
            output.flush()
            previous = current
            emitted += 1
            deadline = max(deadline + window, current.tick + window / 2)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--vllm", required=True)
    parser.add_argument("--out", type=Path, default=Path("live/metrics.jsonl"))
    parser.add_argument("--slos", type=Path, default=Path("configs/slos.yaml"))
    parser.add_argument("--window", type=float, default=10)
    parser.add_argument("--frames", type=int, help="stop after this many frames")
    parser.add_argument("--f2-serving", type=Path)
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--gate", type=Path, default=Path("configs/f1_gate_state.json"))
    parser.add_argument("--lock", type=Path, default=Path("configs/f1_deployment_lock.json"))
    parser.add_argument("--f3-mechanism", type=Path)
    parser.add_argument("--f3-engine", type=Path, help="server settings for F3 v4, used instead of --f3-mechanism")
    args = parser.parse_args(argv)
    if args.f2_serving and not args.audit:
        parser.error("--f2-serving requires --audit")
    if not isfinite(args.window) or args.window <= 0 or (args.frames is not None and args.frames < 1):
        parser.error("--window and --frames must be positive")
    try:
        urls = [urlsplit(base) for base in (args.gateway, args.vllm)]
        if any(url.scheme not in ("http", "https") or not url.hostname or url.username is not None
               or url.port == 0 or url.query or url.fragment for url in urls):
            raise ValueError("scrape URLs must be HTTP(S) base URLs without credentials")
        slos = yaml.safe_load(args.slos.read_text(encoding="utf-8"))
        gate, blame = model_callbacks(args, slos)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as output:
            asyncio.run(collect(args.gateway, args.vllm, output, slos, args.window, args.frames,
                                gate=gate, blame=blame))
    except KeyboardInterrupt:
        return
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
