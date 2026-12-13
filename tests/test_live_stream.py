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


def gateway_sample(count, *, itl=True, process=10, created=10, good=0):
    metric = f'process_start_time_seconds {process}\n'
    metric += f'gateway_requests_total{{group="{GROUP}",probe="0",status="ok"}} {count}\n'
    metric += f'gateway_requests_total{{group="{GROUP}",probe="1",status="ok"}} {count * 100}\n'
    metric += f'gateway_requests_created{{group="{GROUP}",probe="0",status="ok"}} {created}\n'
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
    assert group == pytest.approx({"req_s": 1, "ttft_p95_ms": 5850, "itl_p95_ms": 97.5, "kv_frac": 0.4})
    assert frame["gate"]["last_verdict"] == "UNKNOWN" and frame["blame"] is None
    shared = live.LiveFrames(SLOS, 10).frame(previous, replace(current, vllm=server_sample(group=False)))
    assert shared["groups"][GROUP]["kv_frac"] is None
    assert set(frame) == {"t", "source", "speedup", "window_s", "stale", "groups",
                          "alerts", "gate", "blame", "trend"}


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
