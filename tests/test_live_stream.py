import asyncio
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path

import aiohttp
from aiohttp import web
import pytest

from gateway.app import create_app, load_config
from live import live_stream as live
from stress.mock_vllm import app, serve


GROUP = "ChatGPT-API log"
SLOS = {"targets": {GROUP: {"ttft_p95_s": 3.0, "itl_p95_s": 0.05}}, "window_s": 10}
CONFIG = Path(__file__).resolve().parents[1] / "configs/gateway.yaml"


def gateway_sample(count, *, itl=True, process=10, created=10, good=0, shaped=None):
    metric = f'process_start_time_seconds {process}\n'
    metric += f'gateway_requests_total{{group="{GROUP}",probe="0",status="ok"}} {count}\n'
    metric += f'gateway_requests_total{{group="{GROUP}",probe="1",status="ok"}} {count * 100}\n'
    metric += f'gateway_requests_created{{group="{GROUP}",probe="0",status="ok"}} {created}\n'
    if shaped is not None:
        metric += f'gateway_completed_requests_total{{group="{GROUP}",probe="0"}} {count}\n'
        metric += f'gateway_request_shapes_total{{group="{GROUP}",probe="0",shape="256:64"}} {shaped}\n'
        metric += f'gateway_inflight_by_probe{{group="{GROUP}",probe="0"}} 5\n'
        metric += f'gateway_inflight_by_probe{{group="{GROUP}",probe="1"}} 1000\n'
    for label, edge in (("ttft", 3.0), ("itl", 0.05)):
        if label == "itl" and not itl:
            continue
        metric += f'# TYPE gateway_{label}_seconds histogram\n'
        for bound, observed in ((str(edge), good), (str(edge * 2), count), ("+Inf", count)):
            metric += f'gateway_{label}_seconds_bucket{{group="{GROUP}",probe="0",le="{bound}"}} {observed}\n'
    return live.parse_metrics(metric, 100, 10)


def server_sample(group=True):
    labels = f'{{group="{GROUP}"}}' if group else ""
    return live.parse_metrics(f"vllm:kv_cache_usage_perc{labels} 0.4\n", 100, 10)


def sample(at, count, **fields):
    return live.Snapshot(at, 100 + at, gateway_sample(count, **fields), server_sample())


def test_live_frame_delta_schema_and_unattributed_kv():
    previous = sample(0, 10)
    current = sample(10, 20)
    frame = live.LiveFrames(SLOS, 10).frame(previous, current)
    assert frame["source"] == "live" and frame["speedup"] == 1
    assert frame["window_s"] == 10 and not frame["stale"]
    group = frame["groups"][GROUP]
    assert {key: group[key] for key in ("req_s", "ttft_p95_ms", "itl_p95_ms", "kv_frac")} == pytest.approx(
        {"req_s": 1, "ttft_p95_ms": 5850, "itl_p95_ms": 97.5, "kv_frac": 0.4})
    assert group["shape_mix"] is None and group["completed"] is None
    assert frame["gate"] is None and frame["blame"] is None
    shared = live.LiveFrames(SLOS, 10).frame(previous, replace(current, vllm=server_sample(group=False)))
    assert shared["groups"][GROUP]["kv_frac"] is None
    assert set(frame) == {"t", "source", "speedup", "window_s", "stale", "groups",
                          "alerts", "gate", "blame", "blame_basis", "trend", "forecast"}


def test_counter_reset_and_new_process_do_not_produce_rates():
    model = live.LiveFrames(SLOS, 10)
    for current in (sample(10, 5), sample(10, 50, process=20), sample(10, 50, created=20)):
        row = model.frame(sample(0, 20), current)
        assert row["groups"][GROUP]["req_s"] is None
        assert row["groups"][GROUP]["ttft_p95_ms"] is None
        assert row["trend"] is None


def test_missing_histogram_leaves_only_affected_fields_unknown():
    row = live.LiveFrames(SLOS, 10).frame(sample(0, 10), sample(10, 20, itl=False))
    assert row["groups"][GROUP]["req_s"] == 1
    assert row["groups"][GROUP]["ttft_p95_ms"] == 5850
    assert row["groups"][GROUP]["itl_p95_ms"] is None
    assert row["trend"] is None


def test_stale_scrape_is_not_reused_and_next_contiguous_window_recovers():
    model = live.LiveFrames(SLOS, 10)
    old, fresh = sample(0, 10), sample(10, 20)
    assert model.frame(old, fresh)["trend"] is not None
    failed = live.Snapshot(20, 120, None, None)
    row = model.frame(fresh, failed)
    assert row["stale"] and all(value is None for value in row["groups"][GROUP].values())
    assert all(row[key] is None for key in ("alerts", "gate", "blame", "trend"))
    recovered = sample(30, 40)
    row = model.frame(failed, recovered)
    assert row["stale"] and row["groups"][GROUP]["req_s"] is None
    row = model.frame(recovered, sample(40, 50))
    assert not row["stale"] and row["groups"][GROUP]["req_s"] == 1
    assert row["trend"] is not None


def test_forecast_warns_while_the_shared_cache_fills_and_forgets_after_a_failed_scrape():
    model = live.LiveFrames(SLOS, 10)

    def at(tick, kv):
        gauges = "".join(f'vllm:kv_cache_usage_perc{{engine="{i}"}} {value}\n' for i, value in enumerate(kv))
        return live.Snapshot(tick, 100 + tick, gateway_sample(tick + 1), live.parse_metrics(gauges, 100, 10) if kv else None)

    shots = [at(tick * 10, kv) for tick, kv in enumerate([(.2, .1), (.35, .1), (.5, .1), (.65, .1), (.8, .1), (), (.9, .1)])]
    rows = [model.frame(before, after)["forecast"] for before, after in zip(shots, shots[1:])]
    assert [row and row["warning"] for row in rows] == [False, False, False, True, None, False]
    assert rows[3]["eta_s"] == pytest.approx(13.3, abs=0.1) and rows[3]["evidence"].startswith("simulation only")


def test_explicitly_stale_prometheus_samples_are_unusable():
    assert live.parse_metrics("gauge_with_timestamp 3 40000\n", 100, 10) is None
    assert live.parse_metrics("gauge_with_timestamp 3 98000\n", 100, 10)
    assert live.parse_metrics("# no samples\n", 100, 10) is None


def test_live_alerts_and_forecast_never_read_future_windows():
    def evaluate(observations):
        model = live.LiveFrames(SLOS, 10, compression=1200)
        return [model.frame(before, after) for before, after in zip(observations, observations[1:])]

    prefix = [sample(1000 + i * 10, i * 10) for i in range(8)]
    future = [sample(1000 + i * 10, i * 10, good=(i - 7) * 10) for i in range(8, 13)]
    rows = evaluate(prefix + future)
    assert rows[:7] == evaluate(prefix)
    assert rows[1]["alerts"] is None
    assert rows[2]["alerts"] == [
        {"name": "GatewayTTFTBurn", "group": GROUP, "level": "page"},
        {"name": "GatewayTTFTBurn", "group": GROUP, "level": "ticket"},
    ]
    assert rows[3]["trend"]["confidence"] == "INSUFFICIENT_DATA"
    assert rows[6]["trend"]["per_group"][GROUP] is not None
    assert rows[-1]["alerts"] == []
    changes = rows[-1]["trend"]["per_group"][GROUP]["change_points"]
    assert changes and all(0 < float(change["t"].removesuffix("s")) <= 120 for change in changes)


def test_live_collector_reads_metrics_out_of_band_against_mock_and_gateway(tmp_path):
    async def run():
        async with serve(app()) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=tmp_path / "gateway.jsonl")
            async with serve(create_app(config)) as base, aiohttp.ClientSession() as client:
                async def request():
                    async with client.post(base + "/v1/completions",
                                           json={"model": "test", "prompt": "x", "max_tokens": 3, "stream": True},
                                           headers={"X-Group": GROUP}) as response:
                        response.raise_for_status()
                        await response.read()

                await request()
                output = StringIO()
                task = asyncio.create_task(live.collect(base, upstream, output, SLOS, 0.5, 2))
                try:
                    for _ in range(6):
                        await asyncio.sleep(0.1)
                        await request()
                    await task
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                return [json.loads(line) for line in output.getvalue().splitlines()]

    rows = asyncio.run(run())
    assert len(rows) == 2 and all(row["source"] == "live" and not row["stale"] for row in rows)
    assert rows[0]["groups"][GROUP]["req_s"] > 0
    assert rows[0]["groups"][GROUP]["ttft_p95_ms"] is not None
    assert rows[0]["groups"][GROUP]["itl_p95_ms"] is not None

def test_failed_http_scrape_does_not_stop_the_writer():
    async def run():
        calls = 0

        async def metrics(_):
            nonlocal calls
            calls += 1
            if calls == 2:
                return web.Response(status=503)
            return web.Response(text=f'gateway_requests_total{{group="{GROUP}",probe="0",status="ok"}} {calls}')

        gateway = web.Application()
        gateway.router.add_get("/metrics", metrics)
        output = StringIO()
        async with serve(gateway) as base, serve(app()) as upstream:
            await live.collect(base, upstream, output, SLOS, 0.3, 3)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    missing, baseline, recovered = asyncio.run(run())
    assert missing["stale"] and baseline["stale"] and not recovered["stale"]
    assert missing["groups"][GROUP]["req_s"] is None
    assert baseline["groups"][GROUP]["req_s"] is None
    assert recovered["groups"][GROUP]["req_s"] > 0

def test_live_model_callbacks_get_observed_joint_shapes_concurrency_and_group_load():
    gate_calls, blame_calls = [], []

    def gate(rows, width, *, concurrency):
        gate_calls.append((rows, width, concurrency))
        return {"last_verdict": "RISKY", "reason": "fixture"}

    def blame(rows, width):
        blame_calls.append((rows, width))
        return {GROUP: 1.0}

    model = live.LiveFrames(SLOS, 10, gate=gate, blame=blame)
    before = sample(0, 10, shaped=10)
    after = sample(10, 20, shaped=20)
    frame = model.frame(before, after)
    group = frame["groups"][GROUP]
    assert group["completed"] == 10 and group["concurrency"] == 5
    assert group["shape_mix"] == [{"prompt_tokens": 256, "max_tokens": 64, "completed": 10}]
    assert frame["gate"]["last_verdict"] == "RISKY" and frame["blame"] == {GROUP: 1}
    observations, width, concurrency = gate_calls[0]
    assert width == 10 and concurrency == 5
    assert observations[0][2] == {"group": GROUP, "prompt_tokens": 256, "requested_output_tokens": 64}
    arrivals, width = blame_calls[0]
    assert len(arrivals) == 10 and all(row["group"] == GROUP and 0 <= at < width for at, row in arrivals)
    incomplete = model.frame(after, sample(20, 30, shaped=29))
    assert incomplete["groups"][GROUP]["shape_mix"] is None
    assert incomplete["gate"] is None and incomplete["blame"] is None
    assert len(gate_calls) == len(blame_calls) == 1


def test_new_shape_series_reconcile_against_known_completion_baseline():
    def parse(completed, shape_lines):
        header = f'gateway_completed_requests_total{{group="{GROUP}",probe="0"}} {completed}\n'
        return live.parse_metrics(header + shape_lines, 100, 10)

    first = parse(10, f'gateway_request_shapes_total{{group="{GROUP}",probe="0",shape="256:64"}} 10\n')
    second = parse(15, f'gateway_request_shapes_total{{group="{GROUP}",probe="0",shape="256:64"}} 11\n'
                       f'gateway_request_shapes_total{{group="{GROUP}",probe="0",shape="256:128"}} 4\n')
    count, observed = live.completed_shapes(first, second, GROUP)
    assert count == 5 and [row["completed"] for row in observed] == [1, 4]

def test_never_seen_group_is_idle_and_does_not_blank_live_models():
    quiet = "GPT-4-API log"
    slos = {"targets": {GROUP: SLOS["targets"][GROUP], quiet: SLOS["targets"][GROUP]}, "window_s": 10}

    def gate(rows, width, *, concurrency):
        return {"last_verdict": "OK", "reason": "fixture"}

    model = live.LiveFrames(slos, 10, gate=gate)
    frame = model.frame(sample(0, 10, shaped=10), sample(10, 20, shaped=20))
    assert frame["groups"][quiet]["req_s"] == 0 and frame["groups"][quiet]["shape_mix"] == []
    assert frame["groups"][quiet]["ttft_p95_ms"] is None
    assert frame["gate"]["last_verdict"] == "OK"
    # A group that appears mid-window is still unknown for that one window.
    appeared = sample(20, 30, shaped=30)
    appeared.gateway['gateway_requests_total'][(("group", quiet), ("probe", "0"), ("status", "ok"))] = 3
    late = model.frame(sample(10, 20, shaped=20), appeared)
    assert late["groups"][quiet]["req_s"] is None and late["gate"] is None


def test_late_blame_is_never_carried_to_another_frame():
    from threading import Event

    started = Event()
    release = Event()

    def blame(_rows, _width):
        started.set()
        release.wait(timeout=2)
        return {GROUP: 1.0}

    async def run():
        stage = live.WindowBlame(blame, 0.05)
        group = {"req_s": 1, "shape_mix": [{"prompt_tokens": 256, "max_tokens": 64, "completed": 1}]}
        frame = {"groups": {GROUP: group}, "window_s": 10, "blame": None, "blame_basis": None}
        first, second = frame.copy(), frame.copy()
        try:
            await stage.apply(first)
            assert await asyncio.to_thread(started.wait, 2)
            await stage.apply(second)
        finally:
            release.set()
            await stage.pending
        third = {**frame, "groups": {GROUP: {"req_s": 1, "shape_mix": None}}}
        await stage.apply(third)
        assert all(row["blame"] is None for row in (first, second, third))

    asyncio.run(run())
