import asyncio
import csv
import json
import math
import sys
from contextlib import asynccontextmanager
from random import Random
from types import SimpleNamespace

import pytest

from b200 import loadtest, sweep_manifest
from b200.loadtest import (
    counter_reset,
    fetch_metrics,
    hist,
    hist_delta,
    hist_quantile,
    invalid_reason,
    knee_hint,
    parse_args,
    parse_metrics,
    pick,
)
from b200.sweep_manifest import shape_result
from twinpipe.b200_import import import_points
from twinpipe.cli import main as cli_main
from twinpipe.client import auth_headers
from twinpipe.curves import fit_mechanism, load_points


def test_pick_and_knee_use_client_throughput_when_server_value_is_nan():
    assert pick(math.nan, 0, 10) == 0
    assert pick(math.nan, 10) == 10
    assert math.isnan(pick(math.nan, math.nan))
    points = [
        dict(concurrency=level, valid=True, ttft_p95_s=1,
             out_tok_per_s_server=math.nan, out_tok_per_s_client=rate)
        for level, rate in ((8, 100), (16, 105))
    ]
    assert knee_hint(points) == (8, 16)


@pytest.mark.parametrize(("inputs", "reason"), [
    ((1, 99, 3, False, 85, 80), ""),
    ((1, 98, 3, False, 0, 0), "error rate > 1%"),
    ((0, 100, 0, False, 0, 0), "zero TTFT histogram count delta"),
    ((0, 100, math.nan, False, 0, 0), "TTFT histogram count missing"),
    ((0, 100, 3, True, 0, 0), "negative counter or histogram delta"),
    ((0, 100, -1, False, 0, 0), "negative counter or histogram delta"),
    ((0, 100, 3, False, 85, 79), "CPU-limited client"),
    ((0, 100, 3, False, 85, math.nan), "CPU-limited client"),
    ((0, 100, 3, False, 84, math.nan), ""),
    ((0, 0, 3, False, 0, 0), "no completions"),
    ((2, 98, 0, True, 85, 79),
     "error rate > 1%; zero TTFT histogram count delta; negative counter or histogram delta; CPU-limited client"),
])
def test_level_validity(inputs, reason):
    assert invalid_reason(*inputs) == reason


@pytest.mark.parametrize("options", [
    ["--levels", ""], ["--levels", "1,,2"], ["--levels", "0,2"],
    ["--levels", "1,1"], ["--levels", "2,1"], ["--levels", "1,x"],
    ["--duration", "0"], ["--warmup", "-1"], ["--duration", "nan"],
    ["--token-lo", "100", "--token-hi", "100"],
])
def test_invalid_args_exit_one(options):
    with pytest.raises(SystemExit) as exc:
        parse_args(["--model", "model", *options])
    assert exc.value.code == 1


def test_parse_args_normalizes_levels():
    assert parse_args(["--model", "model", "--levels", "1, 2,4"]).levels == [1, 2, 4]


METRICS = """# TYPE vllm:time_to_first_token_seconds histogram
vllm:time_to_first_token_seconds_bucket{le="0.1"} 2
vllm:time_to_first_token_seconds_bucket{le="0.2"} 6
vllm:time_to_first_token_seconds_bucket{le="+Inf"} 8
vllm:time_to_first_token_seconds_count 8
vllm:time_to_first_token_seconds_sum 1.2
vllm:generation_tokens_total{worker="a"} 12
vllm:generation_tokens_total{worker="b"} 10
"""


def test_parse_metrics_histogram_quantile_and_reset():
    metrics = parse_metrics(METRICS)
    ttft = hist(metrics, ["vllm:time_to_first_token_seconds"])
    assert hist_quantile(ttft, 0.5) == pytest.approx(0.15)
    assert hist_quantile(ttft, 0.95) == pytest.approx(0.2)
    assert hist_delta(ttft, ttft)["count"] == 0
    after = parse_metrics(METRICS.replace('worker="a"} 12', 'worker="a"} 1')
                          .replace('worker="b"} 10', 'worker="b"} 30'))
    assert counter_reset(metrics, after)


def test_gpu_clock_telemetry_uses_only_samples_in_the_level(monkeypatch):
    monkeypatch.setattr(loadtest, "psutil", None)
    monkeypatch.setattr(loadtest, "pynvml", None)
    sampler = loadtest.Sampler(None, "", 0)
    sampler.rows = [
        {"t": 0, "gpu_clock_reasons": 4},
        {"t": 1, "gpu_clock_mhz": 1500, "gpu_mem_clock_mhz": 2200, "gpu_clock_reasons": 0},
        {"t": 2, "gpu_clock_mhz": 1300, "gpu_mem_clock_mhz": 2000, "gpu_clock_reasons": 0x24},
        {"t": 3, "gpu_clock_reasons": 0x24},
        {"t": 4},
    ]
    result = sampler.window(1, 3)
    assert result["gpu_clock_avg"] == 1400
    assert result["gpu_mem_clock_avg"] == 2100
    assert result["gpu_clock_reason_samples"] == 3
    assert json.loads(result["gpu_clock_reasons"]) == {"0x0": 1, "0x24": 2}
    result = sampler.window(4, 5)
    assert result["gpu_clock_reason_samples"] == 0
    assert result["gpu_clock_reasons"] == "{}"


def test_gpu_telemetry_samples_collect_power_and_or_event_reasons(monkeypatch):
    class NvmlError(Exception):
        pass

    ticks = iter((0, 1, 2, 3))
    clocks = iter((1800, 1500, 1300, 1100))
    powers_mw = iter((900000, 350000, 400500, None))
    reasons = iter((0x80, 0, 0x04, 0x20))
    stop = asyncio.Event()

    def get_power(_):
        power = next(powers_mw)
        if power is None:
            stop.set()
            raise NvmlError()
        return power

    async def immediate(*_):
        return None

    monkeypatch.setattr(loadtest, "psutil", None)
    monkeypatch.setattr(loadtest, "pynvml", SimpleNamespace(
        NVMLError=NvmlError,
        nvmlInit=lambda: None,
        nvmlDeviceGetHandleByIndex=lambda _: object(),
        nvmlDeviceGetUtilizationRates=lambda _: SimpleNamespace(gpu=99),
        nvmlDeviceGetMemoryInfo=lambda _: SimpleNamespace(used=0),
        NVML_TEMPERATURE_GPU=0,
        nvmlDeviceGetTemperature=lambda *_: 60,
        NVML_CLOCK_SM=1,
        NVML_CLOCK_MEM=2,
        nvmlDeviceGetClockInfo=lambda _, clock: next(clocks) if clock == 1 else 2000,
        nvmlDeviceGetPowerUsage=get_power,
        nvmlDeviceGetCurrentClocksEventReasons=lambda _: next(reasons),
    ))
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    monkeypatch.setattr(loadtest.asyncio, "sleep", immediate)
    monkeypatch.setattr(loadtest, "fetch_metrics", immediate)

    sampler = loadtest.Sampler(None, "", 0)
    asyncio.run(sampler.run(stop))

    result = sampler.window(1, 3)
    assert result["gpu_clock_avg"] == 1300
    assert result["gpu_clock_min"] == 1100
    assert result["gpu_power_w_avg"] == 375.25
    assert result["gpu_clocks_event_reasons"] == "0x24"
    assert sampler.window(1, 1)["gpu_clocks_event_reasons"] == "0x0"
    empty = sampler.window(4, 5)
    assert math.isnan(empty["gpu_clock_min"])
    assert math.isnan(empty["gpu_power_w_avg"])
    assert empty["gpu_clocks_event_reasons"] == ""


def test_failed_metrics_response_is_missing():
    class Response:
        status = 503

        async def text(self):
            pytest.fail("the failed response body should not be parsed")

    class Session:
        @asynccontextmanager
        async def get(self, url, timeout):
            yield Response()

    assert asyncio.run(fetch_metrics(Session(), "http://localhost")) is None


def test_drain_requires_both_vllm_gauges_to_report_zero(monkeypatch):
    def gauges(running, waiting):
        return parse_metrics(f"vllm:num_requests_running {running}\nvllm:num_requests_waiting {waiting}")

    snapshots = iter((None, parse_metrics("vllm:num_requests_running 0"),
                      gauges(1, 0), gauges(0, 1), gauges(0, 0)))
    sleeps = []

    async def fetch(session, base):
        assert base == "vllm"
        return next(snapshots)

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(loadtest, "fetch_metrics", fetch)
    monkeypatch.setattr(loadtest.asyncio, "sleep", sleep)
    assert asyncio.run(loadtest.drain_level(None, "vllm", []))
    assert sleeps == [1, 1, 1, 1]


def test_drain_timeout_cancels_pending_clients(monkeypatch):
    assert loadtest.DRAIN_TIMEOUT_S == 600
    monkeypatch.setattr(loadtest, "DRAIN_TIMEOUT_S", 0.01)

    async def run():
        started = asyncio.Event()

        async def pending():
            started.set()
            await asyncio.Future()

        worker = asyncio.create_task(pending())
        await started.wait()
        assert not await loadtest.drain_level(None, "vllm", [worker])
        assert worker.cancelled()

    asyncio.run(run())


def test_drain_timeout_invalidates_only_the_next_level(monkeypatch, tmp_path):
    @asynccontextmanager
    async def session(**kwargs):
        yield object()

    async def sample_until_stopped(stop):
        await stop.wait()

    async def run_level(session, base, model, pool, args, level, sampler, lo, hi):
        return dict(concurrency=level, completed=10, errors=0, out_tok_per_s_server=1,
                    ttft_p95_s=0.1, client_cpu_avg=0, gpu_util_avg=0, drained=level != 1,
                    status="complete", invalid_reason="", valid=True)

    monkeypatch.setitem(sys.modules, "aiohttp", SimpleNamespace(
        TCPConnector=dict, ClientTimeout=dict, ClientSession=session,
    ))
    monkeypatch.setattr(loadtest, "Sampler", lambda *_: SimpleNamespace(run=sample_until_stopped))
    monkeypatch.setattr(loadtest, "run_level", run_level)
    monkeypatch.setattr(loadtest, "print_table", lambda *_: None)
    out = tmp_path / "points.csv"
    args = parse_args(["--model", "m", "--levels", "1,2,3", "--out", str(out)])

    assert asyncio.run(loadtest.main(args)) == 2
    with out.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [row["valid"] for row in rows] == ["True", "False", "True"]
    assert [row["invalid_reason"] for row in rows] == ["", "not drained", ""]


def test_zero_completions_stops_remaining_levels(monkeypatch, tmp_path):
    @asynccontextmanager
    async def session(**kwargs):
        yield object()

    async def sample_until_stopped(stop):
        await stop.wait()

    called_levels = []

    async def run_level(session, base, model, pool, args, level, sampler, lo, hi):
        called_levels.append(level)
        completed = 10 if level == 1 else 0
        reason = invalid_reason(0, completed, 1, False, 0, 0)
        return dict(
            concurrency=level, completed=completed, errors=0, out_tok_per_s_server=0,
            ttft_p95_s=0.1, client_cpu_avg=0, gpu_util_avg=0,
            status="complete", invalid_reason=reason, valid=not reason, drained=True,
        )

    monkeypatch.setitem(sys.modules, "aiohttp", SimpleNamespace(
        TCPConnector=dict, ClientTimeout=dict, ClientSession=session,
    ))
    monkeypatch.setattr(loadtest, "Sampler", lambda *_: SimpleNamespace(run=sample_until_stopped))
    monkeypatch.setattr(loadtest, "run_level", run_level)
    monkeypatch.setattr(loadtest, "print_table", lambda *_: None)

    out = tmp_path / "points.csv"
    args = parse_args(["--model", "m", "--levels", "1,2,3", "--out", str(out)])
    assert asyncio.run(loadtest.main(args)) == 2
    assert called_levels == [1, 2]
    with out.open(encoding="utf-8", newline="") as file:
        _, final = csv.DictReader(file)
    assert final["valid"] == "False"
    assert final["invalid_reason"] == "no completions"
    status, levels, reason = shape_result(out, "m", [1, 2, 3], 2)
    assert (status, levels) == ("early_stop", [1, 2])
    assert "no completions" in reason


def test_shape_completion_requires_every_level(tmp_path):
    path = tmp_path / "points.csv"
    path.write_text("concurrency,status,model,valid\n1,complete,m,False\n", encoding="utf-8")
    status, completed, reason = shape_result(path, "m", [1, 2], 2)
    assert (status, completed) == ("early_stop", [1])
    assert "[2]" in reason
    assert shape_result(path, "m", [1], 2) == ("complete", [1], "")
    assert shape_result(path, "other", [1], 2)[0] == "failed"


@pytest.mark.parametrize("legacy", [False, True])
def test_import_b200_points_round_trips_through_sweep_contract(tmp_path, legacy):
    path = tmp_path / "points_p256_o64.csv"
    row = dict(
        valid=True, model="m", prompt_len=256, max_tokens=64, concurrency=4,
        completed=99, errors=1, req_per_s=3, ttft_p50_s=0.1, ttft_p95_s=0.2,
        itl_mean_s=0.015, itl_p95_s=0.02, e2e_p50_s_client=2,
        out_tok_per_s_server="nan", out_tok_per_s_client=192,
    )
    if legacy:
        row["note"] = ""
    else:
        row.update(itl_p50_s=0.01, invalid_reason="", status="complete")
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
        writer.writerow(dict(row, concurrency=8, valid=False))
        writer.writerow(dict(row, concurrency=16, completed=98, errors=2))
        writer.writerow(dict(row, concurrency=32, ttft_p95_s="nan"))
        writer.writerow(dict(row, concurrency=64, ttft_p95_s=""))
    out = tmp_path / "run"
    assert import_points([path], out) == (1, 4)
    point, = load_points(out / "sweep_points.csv")
    assert (point.shape, point.n_requests, point.error_rate) == ("p256_o64", 100, 0.01)
    expected_itl = 0.015 if legacy else 0.01
    assert (point.itl_p50_s, point.throughput_tok_s) == (expected_itl, 192)
    assert point.itl_p50_source == ("mean_fallback" if legacy else "histogram")
    assert fit_mechanism([point]).shapes[0].curves["itl_p50_s"].values == [expected_itl]


async def sse_lines(*lines):
    for line in lines:
        yield line


def test_stream_times_generated_text_and_uses_reported_token_count(monkeypatch):
    clock = iter([10.25, 10.85])
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    stream = sse_lines(
        b": ping",
        b'data: {"choices":[{"text":""}]}',
        b'data: {"choices":[{"text":"first tokens"}]}',
        b'data: {"choices":[{"text":"last tokens"}]}',
        b'data: {"choices":[],"usage":{"completion_tokens":4}}',
        b"data: [DONE]",
    )
    tokens, ttft, itl, chunks = asyncio.run(loadtest.read_completion_stream(stream, 10))
    assert (tokens, chunks) == (4, 2)
    assert ttft == pytest.approx(0.25)
    assert itl == pytest.approx(0.2)


@pytest.mark.parametrize("usage", [False, True])
def test_stream_with_one_text_chunk_leaves_itl_blank(monkeypatch, usage):
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: 10.25))
    lines = [b'data: {"choices":[{"text":"all tokens"}]}']
    if usage:
        lines.append(b'data: {"choices":[],"usage":{"completion_tokens":4}}')
    lines.append(b"data: [DONE]")
    sample = asyncio.run(loadtest.read_completion_stream(sse_lines(*lines), 10))
    assert sample == (4 if usage else None, 0.25, None, 1)


def test_stream_truncated_before_done_is_a_failure(monkeypatch):
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: 2))
    with pytest.raises(ValueError, match="before"):
        asyncio.run(loadtest.read_completion_stream(sse_lines(b'data: {"choices":[{"text":"partial"}]}'), 1))


def test_worker_does_not_post_when_the_window_ends_during_preparation(monkeypatch):
    clock = iter([0.9, 1.0])
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: next(clock)))

    def post(*args, **kwargs):
        pytest.fail("worker posted a request after the window ended")

    args = loadtest.parse_args(["--model", "test", "--max-tokens", "2", "--stream", "--cache-salt", "test-salt"])
    asyncio.run(loadtest.worker(SimpleNamespace(post=post), "base", "m", [[1]], args, 1.0, [],
                                Random(1), 1, 2))


def test_stream_worker_requests_usage_and_writes_per_level_samples(monkeypatch, tmp_path):
    @asynccontextmanager
    async def post(url, json):
        assert json["stream"] is True
        assert json["stream_options"] == {"include_usage": True}
        assert json["cache_salt"] == "test-salt"
        yield SimpleNamespace(status=200, headers={"X-Trace-Id": "test-trace"}, content=sse_lines(
            b'data: {"choices":[{"text":"first"}]}',
            b'data: {"choices":[{"text":"last"}]}',
            b'data: {"choices":[],"usage":{"completion_tokens":2}}',
            b"data: [DONE]",
        ))

    clock = iter([9, 10, 10.3, 10.4, 10.5, 11])
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    samples = []
    args = loadtest.parse_args(["--model", "test", "--max-tokens", "2", "--stream", "--cache-salt", "test-salt"])
    asyncio.run(loadtest.worker(SimpleNamespace(post=post), "base", "m", [[1]], args, 11, samples,
                                Random(1), 1, 2))
    out = tmp_path / "points.csv"
    loadtest.write_request_rows(out, 128, samples, 10, 11)
    with (tmp_path / "points_requests.csv").open(encoding="utf-8", newline="") as file:
        row, = csv.reader(file)
    assert row[:6] == ["128", "1", "0", "0.5", "True", "True"]
    assert row[6] == "2"
    assert [float(value) for value in row[7:9]] == pytest.approx([0.3, 0.1])
    assert row[-2:] == ["test-trace", "True"]


@pytest.mark.parametrize("histogram_complete", [True, False])
def test_stream_level_uses_start_cohort_and_idle_histograms(monkeypatch, tmp_path, histogram_complete):
    async def worker(session, url, model, pool, args, stop_at, results, rnd, lo, hi):
        if stop_at == 1:
            results.append(loadtest.RequestResult(0.5, 1.5, True, 8, 0.9, 9, 2))
        else:
            results.extend((
                loadtest.RequestResult(2, 2.5, True, 8, 0.3, 0.02, 2),
                loadtest.RequestResult(2.8, 4.1, True, 8, 0.4, 0.03, 2),
                loadtest.RequestResult(3, 4.1, True, 8, 9, 9, 2),
            ))

    async def fetch(session, base):
        return next(snapshots)

    def metrics(count, preemptions, running=0):
        return parse_metrics(
            f'vllm:time_to_first_token_seconds_bucket{{le="2.5"}} 0\n'
            f'vllm:time_to_first_token_seconds_bucket{{le="5"}} {count}\n'
            f'vllm:time_to_first_token_seconds_bucket{{le="+Inf"}} {count}\n'
            f'vllm:time_to_first_token_seconds_count {count}\n'
            f'vllm:time_to_first_token_seconds_sum {4.7 * count}\n'
            f'vllm:e2e_request_latency_seconds_count {count if histogram_complete else count + (count == 12)}\n'
            f'vllm:num_requests_running {running}\n'
            f'vllm:num_requests_waiting 0\n'
            f'vllm:request_queue_time_seconds_count {count}\n'
            f'vllm:request_queue_time_seconds_sum {2 * count + running}\n'
            f'vllm:request_prefill_time_seconds_count {count}\n'
            f'vllm:request_prefill_time_seconds_sum {4 * count}\n'
            f'vllm:request_decode_time_seconds_count {count}\n'
            f'vllm:request_decode_time_seconds_sum {8 * count}\n'
            f'vllm:num_preemptions_total {preemptions}\n'
        )

    snapshots = iter((metrics(10, 3), metrics(11, 9, running=1), metrics(12, 9)))
    clock = iter([0, 1, 2, 3, 4])
    monkeypatch.setattr(loadtest, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    monkeypatch.setattr(loadtest, "worker", worker)
    monkeypatch.setattr(loadtest, "fetch_metrics", fetch)
    sampler = SimpleNamespace(window=lambda *_: {"client_cpu_avg": 10, "gpu_util_avg": 95})
    args = SimpleNamespace(seed=0, warmup=1, duration=1, stream=True, kv_capacity_seqs=0.5,
                           out=str(tmp_path / "points.csv"))
    point = asyncio.run(loadtest.run_level(None, "base", "m", [], args, 1, sampler, 1, 2))
    assert point["valid"] and point["drained"]
    assert point["queue_time_mean_s"] == 3
    assert point["prefill_time_mean_s"] == 4
    assert point["decode_time_mean_s"] == 8
    assert point["histogram_cohort_ok"] == histogram_complete
    if histogram_complete:
        assert point["ttft_p95_s"] == pytest.approx(4.875)
    else:
        assert math.isnan(point["ttft_p95_s"])
    assert point["ttft_p95_s_client"] == pytest.approx(0.4)
    assert point["ttft_p50_s_client"] == pytest.approx(0.3)
    assert point["itl_p95_s_client"] == pytest.approx(0.03)
    assert point["e2e_p95_s_client"] == pytest.approx(1.3)
    assert point["ttft_samples_client"] == point["itl_samples_client"] == point["completed"] == 2
    assert point["beyond_kv_capacity"] is True
    assert point["kv_capacity_seqs"] == 0.5 and point["preemptions"] == 6


def test_kv_capacity_accepts_vllm_thousands_separator(tmp_path):
    log = tmp_path / "vllm.log"
    log.write_text("loading\n", encoding="utf-8")
    assert loadtest.parse_kv_cache_tokens(log) is None
    log.write_text("INFO GPU KV cache size: 477,504 tokens\n", encoding="utf-8")
    assert loadtest.parse_kv_cache_tokens(log) == 477504


def test_import_streaming_points_uses_only_client_latency(tmp_path):
    path = tmp_path / "points_p256_o64.csv"
    row = dict(
        valid=True, stream=True, model="m", prompt_len=256, max_tokens=64, concurrency=128,
        completed=100, errors=0, req_per_s=3, ttft_p50_s=4, ttft_p95_s=4.8,
        itl_p50_s=0.1, itl_p95_s=0.2, e2e_p50_s_server=2, out_tok_per_s_client=192,
        ttft_p50_s_client=0.3, ttft_p95_s_client=0.6, itl_p50_s_client=0.01, itl_p95_s_client=0.02,
        e2e_p50_s_client=1.75, kv_capacity_seqs=186.525, beyond_kv_capacity=False,
    )
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
        writer.writerow(dict(row, concurrency=256, ttft_p95_s_client="nan"))
        writer.writerow(dict(row, concurrency=384, itl_p50_s_client=""))
        writer.writerow(dict(row, concurrency=256, beyond_kv_capacity=True))
    out = tmp_path / "run"
    assert import_points([path], out) == (2, 2)
    point, wall = load_points(out / "sweep_points.csv")
    assert wall.beyond_kv_capacity is True and wall.kv_capacity_seqs == 186.525
    assert fit_mechanism([point, wall]).shapes[0].max_measured_concurrency == 128
    assert point.e2e_p50_s == 1.75
    assert (point.ttft_p50_s, point.ttft_p95_s, point.itl_p50_s, point.itl_p95_s) == (0.3, 0.6, 0.01, 0.02)
    assert point.itl_p50_source == "client_stream"


def test_manifest_publishes_request_csv_outside_points_glob(monkeypatch, tmp_path):
    source = tmp_path / ".points_p256_o64_run.csv"
    source.write_text("concurrency,status,model\n128,complete,m\n", encoding="utf-8")
    requests = tmp_path / ".points_p256_o64_run_requests.csv"
    requests.write_text("concurrency,ttft_s\n128,0.3\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "sweep_manifest.py", "record", str(tmp_path), "256:64", "128",
        "m", "sha", "p256_o64", "0", str(source),
    ])
    assert sweep_manifest.main() == 0
    assert (tmp_path / "requests_p256_o64.csv").read_text(encoding="utf-8") == "concurrency,ttft_s\n128,0.3\n"
    assert [p.name for p in tmp_path.glob("points_*.csv")] == ["points_p256_o64.csv"]


def test_import_cli_prints_skip_count(monkeypatch, capsys):
    monkeypatch.setattr("twinpipe.b200_import.import_points", lambda *_: (1, 4))
    cli_main(["import-b200", "--points", "points.csv", "--out", "run"])
    assert "skipped 4 rows" in capsys.readouterr().out


def test_auth_comes_from_environment(monkeypatch):
    monkeypatch.delenv("OPS_API_KEY", raising=False)
    assert auth_headers() == {}
    monkeypatch.setenv("OPS_API_KEY", "test-value")
    assert auth_headers() == {"Authorization": "Bearer test-value"}

def test_missing_or_empty_phase_is_blank():
    start = parse_metrics("vllm:request_queue_time_seconds_count 2\nvllm:request_queue_time_seconds_sum 1")
    end = parse_metrics("vllm:request_queue_time_seconds_count 3\nvllm:request_queue_time_seconds_sum 1")
    assert loadtest.phase_means(start, end) == {
        "queue_time_mean_s": 0, "prefill_time_mean_s": None, "decode_time_mean_s": None}
    assert loadtest.phase_means(start, start)["queue_time_mean_s"] is None


def test_enginecore_cpu_baseline_survives_child_rediscovery():
    class Process:
        def __init__(self, pid):
            self.pid = pid
            self.primed = False

        def __eq__(self, other):
            return self.pid == other.pid

        def __hash__(self):
            return self.pid

        def children(self, recursive):
            assert recursive
            return [Process(2)]

        def cpu_percent(self, interval):
            value = {1: 2, 2: 108}[self.pid] if self.primed else 0
            self.primed = True
            return value

    sampler = loadtest.Sampler.__new__(loadtest.Sampler)
    sampler.vllm = Process(1)
    sampler.cpu_handles = {}
    assert sampler._vllm_cpu() == 0
    assert sampler._vllm_cpu() == 110


def test_fmt_uses_ascii_for_missing_measurements():
    assert loadtest.fmt(float("nan")) == "-"
    assert all(loadtest.fmt(value).isascii() for value in (float("nan"), 1.25, 42, "not drained", "\u2014"))


def test_openloop_table_labels_rate_and_displays_client_latency_only(capsys):
    point = dict(concurrency=1, arrival_rate_req_per_s=10, out_tok_per_s_server=640, req_per_s=10,
                 e2e_p95_s_client=0.5, completed=200, kv_max=12, waiting_avg=0, kv_capacity_seqs=100,
                 beyond_kv_capacity=False, preemptions=0, gpu_util_avg=65, client_cpu_avg=10,
                 invalid_reason="", stream=True, ttft_p95_s=987, itl_mean_s=987, ttft_p95_s_client=0.15,
                 ttft_samples_client=200, itl_p95_s_client=0.03, itl_samples_client=199)
    assert loadtest.print_table([point], "fixture", "open-loop") is None
    report = capsys.readouterr().out
    assert "fixture (open-loop)" in report and "arrival_rate_req_per_s" in report
    assert "ttft_p95_s_client" in report and "0.150" in report
    assert "987" not in report and "low n" in report and "Knee hint" not in report
