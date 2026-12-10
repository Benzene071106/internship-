"""Open-loop request admission, timing, and output accounting."""
import asyncio
from collections import Counter
from contextlib import contextmanager
import json
import math
import os
import random
import signal
from time import perf_counter, process_time, time

import aiohttp

from b200.loadtest import make_prompt_pool, read_completion_stream

from .plan import percentile


MODEL = "Qwen/Qwen3-32B-FP8"
DRAIN_SECONDS = 120
CPU_INTERVAL_S = 10
TOKEN_LO, TOKEN_HI = 1000, 30000


class Prompts:
    def __init__(self, arrivals, seed):
        self.seed = seed
        self.alphabet = list(range(TOKEN_LO, TOKEN_HI + 1))
        random.Random(seed).shuffle(self.alphabet)
        self.singles = {}
        max_multi = -1
        for item in arrivals:
            if item.row.request_tokens < 1:
                raise ValueError("Cannot create a unique prompt with zero request tokens")
            if item.row.request_tokens == 1:
                self.singles[item.index] = len(self.singles)
            else:
                max_multi = max(max_multi, item.index)
        self.multi_first = len(self.alphabet) - len(self.singles)
        if self.multi_first < 0 or max_multi >= self.multi_first * len(self.alphabet):
            raise ValueError("Trace window cannot be assigned unique prefixes in the benchmark token range")

    def build(self, item):
        if item.index in self.singles:
            return [self.alphabet[self.singles[item.index]]]
        # A unique two-token nonce prevents prefix reuse even when token one wraps.
        second, first = divmod(item.index, self.multi_first)
        tokens = make_prompt_pool(1, item.row.request_tokens, self.seed + item.index, TOKEN_LO, TOKEN_HI)[0]
        tokens[:2] = [self.alphabet[first + len(self.singles)], self.alphabet[second]]
        return tokens


@contextmanager
def stop_signals(stop):
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {number: signal.getsignal(number) for number in signals}
    for number in signals:
        signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set))
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


async def wait_to(deadline, stop):
    while not stop.is_set():
        remaining = deadline - perf_counter()
        if remaining <= 0:
            return
        try:
            await asyncio.wait_for(stop.wait(), remaining)
        except asyncio.TimeoutError:
            continue


async def run_replay(arrivals, duration, gateway, out, *, part="fit", max_inflight=1024, seed=7, trace_window=None):
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be finite and positive")
    if type(max_inflight) is not int or max_inflight < 1:
        raise ValueError("--max-inflight must be a positive integer")
    indices = set()
    previous = -math.inf
    for item in arrivals:
        if type(item.index) is not int or item.index < 0 or item.index in indices:
            raise ValueError("arrival indices must be unique nonnegative integers")
        if (not math.isfinite(item.scheduled_s) or not 0 <= item.scheduled_s < duration
                or item.scheduled_s < previous):
            raise ValueError("arrivals must be ordered inside the measurement window")
        indices.add(item.index)
        previous = item.scheduled_s
    prompts = Prompts(arrivals, seed)
    out.mkdir(parents=True, exist_ok=True)
    destinations = [out / name for name in ("requests.jsonl", "events.jsonl", "summary.json")]
    if any(path.exists() for path in destinations):
        raise FileExistsError("Replay outputs already exist in " + str(out))
    stop = asyncio.Event()
    active = {}
    task_errors = []
    counts = Counter()
    sheds = Counter()
    lags = []

    def record_line(file, record):
        file.write(json.dumps(record) + "\n")

    def event(kind, details):
        record_line(events, {"schema_version": "1", "ts": time(), "type": kind, "details": details})
        events.flush()

    def save(record):
        counts[record["status"]] += 1
        if record["status"] == "shed":
            sheds[record["group"]] += 1
        if record["send_lag_s"] is not None:
            lags.append(record["send_lag_s"])
        record_line(requests, record)

    def new_record(item):
        return dict(trace_id=f"{part}-{item.index}", group=item.row.group,
                    scheduled_s=item.scheduled_s, sent_s=None, send_lag_s=None, status="error",
                    http_code=None, ttft_s=None, e2e_s=None, prompt_tokens=item.row.request_tokens,
                    output_tokens=None, requested_output_tokens=item.row.response_tokens)

    async def sent(session, ctx, params):
        record = ctx.trace_request_ctx
        record["sent_s"] = perf_counter() - start
        record["send_lag_s"] = record["sent_s"] - record["scheduled_s"]

    async def send_one(item, record):
        try:
            if stop.is_set():
                record["status"] = "cancelled"
                return
            body = dict(model=MODEL, prompt=prompts.build(item), max_tokens=item.row.response_tokens,
                        min_tokens=item.row.response_tokens, ignore_eos=True, stream=True,
                        temperature=0, stream_options={"include_usage": True})
            headers = {"X-Group": item.row.group, "X-Probe": "0", "X-Trace-Id": record["trace_id"]}
            async with client.post(gateway.rstrip("/") + "/v1/completions", json=body, headers=headers,
                                   trace_request_ctx=record, allow_redirects=False) as response:
                record["http_code"] = response.status
                if response.status != 200:
                    await response.read()
                    return
                output, ttft, _, _ = await read_completion_stream(response.content, start + record["sent_s"])
                record.update(status="ok", ttft_s=ttft, output_tokens=output)
        except asyncio.CancelledError:
            record["status"] = "cancelled"
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError):
            pass
        finally:
            if record["sent_s"] is not None:
                record["e2e_s"] = perf_counter() - start - record["sent_s"]

    def finished(task):
        record = active.pop(task)
        # A task cancelled before its first instruction never enters send_one's
        # finally block. Completion callbacks still account for it exactly once.
        if task.cancelled():
            record["status"] = "cancelled"
        elif (exc := task.exception()) is not None:
            task_errors.append(exc)
            stop.set()
        try:
            save(record)
        except Exception as exc:
            task_errors.append(exc)
            stop.set()

    trace = aiohttp.TraceConfig()
    trace.on_request_headers_sent.append(sent)
    key = os.environ.get("OPS_API_KEY")
    auth = {"Authorization": f"Bearer {key}"} if key else {}
    with stop_signals(stop), destinations[0].open("x", encoding="utf-8") as requests, destinations[1].open(
        "x", encoding="utf-8"
    ) as events, destinations[2].open("x", encoding="utf-8") as summary_file:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), trace_configs=[trace],
                                         headers=auth, timeout=aiohttp.ClientTimeout(total=600)) as client:
            event("replay_start", dict(trace_window or {}, part=part, planned=len(arrivals),
                                       duration_s=duration, seed=seed))
            start = perf_counter()
            cpu_wall = start
            cpu_start = process_time()
            cpu_samples = []

            def sample_cpu():
                nonlocal cpu_wall, cpu_start
                now = perf_counter()
                elapsed = now - cpu_wall
                if elapsed >= CPU_INTERVAL_S:
                    current_cpu = process_time()
                    cpu_samples.append(100 * (current_cpu - cpu_start) / elapsed)
                    cpu_wall, cpu_start = now, current_cpu

            async def monitor_cpu():
                while True:
                    await asyncio.sleep(max(0, cpu_wall + CPU_INTERVAL_S - perf_counter()))
                    sample_cpu()

            cpu_monitor = asyncio.create_task(monitor_cpu())
            processed = 0
            pending = set()
            failure = None
            phase = "dispatch"
            try:
                for item in arrivals:
                    await wait_to(start + item.scheduled_s, stop)
                    if stop.is_set():
                        break
                    record = new_record(item)
                    if len(active) >= max_inflight:
                        record["status"] = "shed"
                        save(record)
                    else:
                        task = asyncio.create_task(send_one(item, record))
                        active[task] = record
                        task.add_done_callback(finished)
                    processed += 1
                    if processed % 64 == 0:
                        await asyncio.sleep(0)
                if not stop.is_set():
                    await wait_to(start + duration, stop)
                sample_cpu()
                cpu_monitor.cancel()
                await asyncio.gather(cpu_monitor, return_exceptions=True)
                phase = "drain"
                if active:
                    _, pending = await asyncio.wait(tuple(active), timeout=DRAIN_SECONDS)
            except (asyncio.CancelledError, Exception) as exc:
                failure = exc
                stop.set()
            finally:
                # Keep the session and output handles alive until every child has
                # finished. Shield cleanup against repeated caller cancellation.
                async def cleanup():
                    cpu_monitor.cancel()
                    children = tuple(active)
                    for task in children:
                        task.cancel()
                    await asyncio.gather(cpu_monitor, *children, return_exceptions=True)

                cleanup_task = asyncio.create_task(cleanup())
                while not cleanup_task.done():
                    try:
                        await asyncio.shield(cleanup_task)
                    except asyncio.CancelledError as exc:
                        if failure is None:
                            failure = exc
                        stop.set()
                cleanup_task.result()

        p99 = percentile(lags, 0.99)
        reasons = []
        if isinstance(failure, asyncio.CancelledError):
            reasons.append("replay cancelled")
        elif failure is not None:
            reasons.append(f"{phase} failed")
        if task_errors:
            reasons.append("request task failed")
        if pending:
            reasons.append("drain timed out")
        if p99 is not None and p99 > 0.050:
            reasons.append("send_lag p99 > 50 ms")
        cpu_max = max(cpu_samples, default=None)
        cpu_mean = sum(cpu_samples) / len(cpu_samples) if cpu_samples else None
        if cpu_max is not None and cpu_max > 85:
            reasons.append("client CPU > 85%")
        if stop.is_set():
            reasons.append("replay interrupted")
        summary = {
            "part": part, "planned": len(arrivals), "unsent_on_stop": len(arrivals) - processed,
            "counts": {status: counts[status] for status in ("ok", "error", "shed", "cancelled")},
            "send_lag_p50_s": percentile(lags, 0.5), "send_lag_p99_s": p99,
            "shed_by_group": dict(sheds), "client_cpu_pct": cpu_mean,
            "client_cpu_pct_max": cpu_max, "client_cpu_pct_mean": cpu_mean,
            "drain_timed_out": bool(pending),
            "valid": not reasons, "invalid_reasons": reasons,
        }
        json.dump(summary, summary_file, indent=2)
        summary_file.write("\n")
        event("replay_stop", summary)
        if failure is not None:
            raise failure
        if task_errors:
            raise task_errors[0]
        return summary
