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

from live.signals import evaluate_burn_alerts, rules_for, trend_for, window_models


KV_METRICS = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc")
TREND_WINDOWS = 60
RESTART_METRICS = ("process_start_time_seconds", "gateway_requests_created",
                   "gateway_ttft_seconds_created", "gateway_itl_seconds_created")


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


class LiveFrames:
    def __init__(self, slos, window, *, compression=1):
        self.targets = slos["targets"]
        self.window = window
        self.origin = None
        self.rules = tuple(rules_for(slos, compression))
        self.history = deque()
        self.horizon = max((rule[4] for rule in self.rules), default=0)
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

    def frame(self, previous, current):
        if self.origin is None:
            self.origin = previous.tick
        width = current.tick - previous.tick
        gap = not 0 < width <= 1.5 * self.window
        before, after = previous.gateway, current.gateway
        gateway_ready = not gap and before is not None and after is not None and not restarted(before, after)
        vllm_ready = current.vllm is not None
        groups, counts = {}, {}
        for group, targets in sorted(self.targets.items()):
            rate = None
            latencies = dict.fromkeys(("ttft", "itl"))
            if gateway_ready:
                name = "gateway_requests_total"
                values = delta(series(before, name, group=group, probe="0"),
                               series(after, name, group=group, probe="0"))
                if values is not None:
                    rate = sum(values.values()) / width
                for metric in latencies:
                    buckets = histogram(before, after, metric, group)
                    latencies[metric] = quantile_ms(buckets)
                    edge = targets.get(f"{metric}_p95_s")
                    if buckets and edge in buckets:
                        counts[group, metric] = (buckets[inf] - buckets[edge], buckets[inf])
            groups[group] = {"req_s": rate, "ttft_p95_ms": latencies["ttft"], "itl_p95_ms": latencies["itl"],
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
        gate, blame = window_models(None, None, (), (), width,
                                    aggregate_traffic=any((group["req_s"] or 0) > 0 for group in groups.values()))
        return {"t": datetime.fromtimestamp(current.epoch, timezone.utc).isoformat().replace("+00:00", "Z"),
                "source": "live", "speedup": 1, "window_s": width, "stale": not (gateway_ready and vllm_ready),
                "groups": groups, "alerts": alerts, "gate": gate, "blame": blame,
                "trend": trend_for(self.forecast, self.targets, self.window)}


async def scrape(client, base, max_age):
    try:
        async with client.get(base.rstrip("/") + "/metrics", allow_redirects=False) as response:
            if response.status != 200:
                return None
            return parse_metrics(await response.text(), time(), max_age)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None


async def collect(gateway, vllm, output, slos, window, frames=None):
    loop = asyncio.get_running_loop()
    model = LiveFrames(slos, window)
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
            frame = model.frame(previous, current)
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
    args = parser.parse_args(argv)
    if not isfinite(args.window) or args.window <= 0 or (args.frames is not None and args.frames < 1):
        parser.error("--window and --frames must be positive")
    try:
        urls = [urlsplit(base) for base in (args.gateway, args.vllm)]
        if any(url.scheme not in ("http", "https") or not url.hostname or url.username is not None
               or url.port == 0 or url.query or url.fragment for url in urls):
            raise ValueError("scrape URLs must be HTTP(S) base URLs without credentials")
        slos = yaml.safe_load(args.slos.read_text(encoding="utf-8"))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as output:
            asyncio.run(collect(args.gateway, args.vllm, output, slos, args.window, args.frames))
    except KeyboardInterrupt:
        return
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
