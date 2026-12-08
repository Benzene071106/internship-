import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import UUID

import aiohttp
from aiohttp import web
from prometheus_client.parser import text_string_to_metric_families
import pytest

from gateway.__main__ import main as gateway_main
from gateway.app import create_app, load_config


CONFIG = Path(__file__).resolve().parents[1] / "configs" / "gateway.yaml"
FIRST_DELAY = 0.080
TOKEN_DELAY = 0.040
N = 3


def sse(event):
    return b"data: " + json.dumps(event).encode() + b"\r\n\r\n"


def stream_bytes(chat):
    metadata = {"id": "demo", "created": 1, "model": "test-model"}
    choices = []
    for index in range(N):
        choice = ({"delta": {"content": str(index)}} if chat else {"text": str(index)})
        choices.append(sse(dict(metadata, choices=[dict(choice, index=0)])))
    empty = {"delta": {"role": "assistant"}} if chat else {"text": ""}
    finish = {"delta": {}} if chat else {"text": ""}
    return [
        sse(dict(metadata, choices=[dict(empty, index=0)])),
        *choices,
        sse(dict(metadata, choices=[dict(finish, index=0, finish_reason="stop")])),
        sse(dict(metadata, choices=[], usage={"prompt_tokens": 7, "completion_tokens": N,
                                              "total_tokens": 7 + N})),
        b"data: [DONE]\r\n\r\n",
    ]


def mock_app(delay=True, release_first=None, timings=None):
    async def complete(request):
        start = perf_counter()
        body = await request.json()
        assert body["stream"] is True
        assert body["stream_options"]["include_usage"] is True
        if body.get("model") == "error":
            return web.json_response({"error": "mock failure"}, status=500)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        if body.get("model") == "timeout":
            await asyncio.sleep(0.1)
            return response
        if body.get("model") == "partial":
            await response.write(stream_bytes(False)[1])
            await asyncio.sleep(0.1)
            return response
        for index, data in enumerate(stream_bytes(request.path.endswith("/chat/completions"))):
            if delay and 1 <= index <= N:
                await asyncio.sleep(FIRST_DELAY if index == 1 else TOKEN_DELAY)
            if index == 1:
                first = perf_counter()
            if index == 1 and delay:
                await response.write(data[:8])
                await response.write(data[8:])
            else:
                if timings is not None and data == b"data: [DONE]\r\n\r\n":
                    timings.append((start, first, perf_counter()))
                await response.write(data)
            if index == 1 and release_first is not None:
                await release_first.wait()
        return response

    async def healthy(request):
        return web.Response()

    app = web.Application()
    app.router.add_get("/health", healthy)
    app.router.add_post("/v1/completions", complete)
    app.router.add_post("/v1/chat/completions", complete)
    return app


@asynccontextmanager
async def serve(app):
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


@asynccontextmanager
async def setup(tmp_path, *, timeout=2, delay=True, release_first=None, timings=None):
    async with serve(mock_app(delay=delay, release_first=release_first, timings=timings)) as upstream:
        config = replace(load_config(CONFIG), upstream_url=upstream,
                         timeout_s=timeout, log_path=tmp_path / "requests.jsonl")
        async with serve(create_app(config)) as gateway:
            yield upstream, gateway, config.log_path


def logs(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_proxy_measures_streams_and_labels_requests(tmp_path):
    async def run():
        timings = []
        async with setup(tmp_path, timings=timings) as (_, gateway, log_path), aiohttp.ClientSession() as client:
            async with client.get(gateway + "/health") as response:
                assert response.status == 200
            async with client.post(gateway + "/v1/completions", json={"model": "test-model", "stream": True},
                                   headers={"X-Group": "lab", "X-Trace-Id": "known-trace"}) as response:
                assert response.headers["X-Trace-Id"] == "known-trace"
                assert response.content_type == "text/event-stream"
                assert await response.read() == b"".join(stream_bytes(False))

            async with client.post(gateway + "/v1/chat/completions",
                                   json={"model": "test-model", "stream": False},
                                   headers={"X-Group": "lab", "X-Probe": "1"}) as response:
                trace = response.headers["X-Trace-Id"]
                assert UUID(trace).version == 4
                result = await response.json()
                assert result["object"] == "chat.completion"
                assert result["usage"]["completion_tokens"] == N
                assert result["choices"][0]["message"] == {"role": "assistant", "content": "012"}
                assert result["choices"][0]["finish_reason"] == "stop"

            async with client.post(gateway + "/v1/completions", json={"model": "test-model"}) as response:
                assert (await response.json())["choices"][0]["text"] == "012"

            async with client.get(gateway + "/metrics") as response:
                samples = [sample for family in text_string_to_metric_families(await response.text())
                           for sample in family.samples]
            for metric in ("ttft", "itl", "e2e"):
                counts = [sample for sample in samples if sample.name == f"gateway_{metric}_seconds_count"]
                assert {(c.labels["group"], c.labels["probe"]): c.value for c in counts} == {
                    ("lab", "0"): 1, ("lab", "1"): 1, ("default", "0"): 1,
                }
                production = [c for c in counts if c.labels["probe"] == "0"]
                assert sum(c.value for c in production) == 2
            assert any(sample.name == "gateway_ttft_seconds_bucket" and sample.labels["le"] == "1.5"
                       for sample in samples)
            assert any(sample.name == "gateway_tokens_total"
                       and sample.labels == {"group": "lab", "direction": "prompt"}
                       and sample.value == 14 for sample in samples)
            assert all(sample.value == 0 for sample in samples if sample.name == "gateway_inflight")

            rows = logs(log_path)
            assert [row["trace_id"] for row in rows[:2]] == ["known-trace", trace]
            assert len(rows) == len(timings) == 3
            for row, (start, first, done) in zip(rows, timings):
                assert row["schema_version"] == "1"
                assert row["status"] == "ok" and row["http_code"] == 200
                assert row["prompt_tokens"] == 7 and row["output_tokens"] == N
                assert row["ttft_s"] == pytest.approx(first - start, abs=0.020)
                assert row["itl_mean_s"] == pytest.approx((done - first) / (N - 1), abs=0.020)
                assert row["e2e_s"] == pytest.approx(done - start, abs=0.020)

    asyncio.run(run())


def test_sse_reaches_client_before_upstream_finishes(tmp_path):
    async def run():
        release = asyncio.Event()
        async with setup(tmp_path, delay=False, release_first=release) as (_, gateway, _):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1)) as client:
                async with client.post(gateway + "/v1/completions", json={"stream": True}) as response:
                    prefix = b"".join(stream_bytes(False)[:2])
                    assert await response.content.readexactly(len(prefix)) == prefix
                    release.set()
                    assert (await response.read()).endswith(b"data: [DONE]\r\n\r\n")

    asyncio.run(run())


def test_errors_keep_status_and_flush_logs(tmp_path):
    async def run():
        async with setup(tmp_path, timeout=0.035) as (_, gateway, log_path), aiohttp.ClientSession() as client:
            for model, expected in (("error", 500), ("timeout", 504)):
                async with client.post(gateway + "/v1/completions",
                                       json={"model": model, "stream": True}) as response:
                    assert response.status == expected
                    assert "error" in await response.json()
                    row = logs(log_path)[-1]
                    assert row["trace_id"] == response.headers["X-Trace-Id"]
                    assert row["status"] == "error" and row["http_code"] == expected
                    assert all(row[key] is None for key in
                               ("ttft_s", "itl_mean_s", "prompt_tokens", "output_tokens"))

            async with client.post(gateway + "/v1/completions",
                                   json={"model": "partial", "stream": True}) as response:
                assert response.status == 200
                assert b"[DONE]" not in await response.read()
            row = logs(log_path)[-1]
            assert row["status"] == "error" and row["http_code"] == 200
            assert row["ttft_s"] is not None and row["itl_mean_s"] is None

            async with client.get(gateway + "/metrics") as response:
                assert 'gateway_requests_total{group="default",probe="0",status="error"} 3.0' in await response.text()

    asyncio.run(run())


def test_health_returns_503_when_upstream_is_unhealthy(tmp_path):
    async def run():
        upstream = web.Application()
        async with serve(upstream) as url:
            config = replace(load_config(CONFIG), upstream_url=url, log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async with client.get(gateway + "/health") as response:
                    assert response.status == 503

    asyncio.run(run())


def test_missing_slo_edge_fails_startup(tmp_path, monkeypatch, capsys):
    (tmp_path / "slos.yaml").write_text("targets: {test: {ttft_p95_s: 0.123}}\n", encoding="utf-8")
    bad = tmp_path / "gateway.yaml"
    bad.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["gateway", "--config", str(bad)])
    with pytest.raises(SystemExit) as exc:
        gateway_main()
    assert exc.value.code == 2
    assert "ttft_p95_s=0.123 must be a ttft bucket edge" in capsys.readouterr().err


def test_report_gateway_overhead_at_200_concurrent_requests(tmp_path):
    async def run():
        concurrent = 200
        body = {"model": "test-model", "stream": True, "stream_options": {"include_usage": True}}

        async def wave(client, base):
            async def request():
                start = perf_counter()
                async with client.post(base + "/v1/completions", json=body) as response:
                    assert response.status == 200
                    assert (await response.read()).endswith(b"data: [DONE]\r\n\r\n")
                return perf_counter() - start

            elapsed = sorted(await asyncio.gather(*(request() for _ in range(concurrent))))
            return elapsed[math.ceil(0.95 * concurrent) - 1] * 1000

        async with setup(tmp_path, delay=False) as (upstream, gateway, _):
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as direct:
                async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as proxied:
                    await wave(direct, upstream)
                    await wave(proxied, gateway)
                    added = []
                    for trial in range(3):
                        if trial % 2:
                            gateway_ms = await wave(proxied, gateway)
                            direct_ms = await wave(direct, upstream)
                        else:
                            direct_ms = await wave(direct, upstream)
                            gateway_ms = await wave(proxied, gateway)
                        added.append(gateway_ms - direct_ms)
                        print(f"trial {trial + 1}: direct p95={direct_ms:.2f} ms, "
                              f"gateway p95={gateway_ms:.2f} ms, added={added[-1]:+.2f} ms")
                    print(f"gateway added p95 (200 concurrent, median of 3 paired trials): {median(added):+.2f} ms")

    asyncio.run(run())
