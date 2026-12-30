import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import re
from time import perf_counter, process_time
from uuid import UUID

import aiohttp
from aiohttp import web
from prometheus_client.parser import text_string_to_metric_families
import pytest

from gateway import app as gateway_app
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


def mock_app(delay=True, release_first=None, timings=None, received=None):
    async def complete(request):
        start = perf_counter()
        body = await request.json()
        if received is not None:
            received.append(body)
        assert body["stream"] is True
        assert body["stream_options"]["include_usage"] is True
        if body.get("model") == "error":
            return web.json_response({"error": "mock failure"}, status=500)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        if body.get("model") == "timeout":
            await asyncio.sleep(3)  # longer than the timeout of any test that asks for this
            return response
        if body.get("model") == "partial":
            await response.write(stream_bytes(False)[1])
            await asyncio.sleep(3)  # longer than the timeout of any test that asks for this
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
async def setup(tmp_path, *, timeout=2, delay=True, release_first=None, timings=None, received=None, gateway_builder=create_app):
    async with serve(mock_app(delay=delay, release_first=release_first, timings=timings, received=received)) as upstream:
        config = replace(load_config(CONFIG), upstream_url=upstream,
                         timeout_s=timeout, log_path=tmp_path / "requests.jsonl")
        async with serve(gateway_builder(config)) as gateway:
            yield upstream, gateway, config.log_path


def logs(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_functional_limits_are_per_group_and_release_after_completion(tmp_path):
    async def run():
        first = asyncio.Event()
        def gateway_with_limits(config):
            return create_app(replace(config, group_limits={"first": 1, "second": 1}))

        async with setup(tmp_path, delay=False, release_first=first,
                         gateway_builder=gateway_with_limits) as (_, gateway, log_path):
            async with aiohttp.ClientSession() as client:
                async def complete(group, trace):
                    return await client.post(gateway + "/v1/completions", json={"stream": True},
                                             headers={"X-Group": group, "X-Trace-Id": trace})

                async with await complete("first", "first-inflight") as held:
                    assert held.status == 200
                    async with await complete("first", "first-limited") as denied:
                        assert denied.status == 429
                        assert denied.headers["X-Trace-Id"] == "first-limited"
                    async with await complete("second", "other-group") as other:
                        assert other.status == 200
                        first.set()
                        await other.read()
                    await held.read()
                async with await complete("first", "first-again") as next_request:
                    assert next_request.status == 200
                    await next_request.read()
        by_trace = {row["trace_id"]: row for row in logs(log_path)}
        assert by_trace["first-limited"]["http_code"] == 429
        assert by_trace["first-again"]["status"] == "ok"
    asyncio.run(run())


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
        async with setup(tmp_path, timeout=1) as (_, gateway, log_path), aiohttp.ClientSession() as client:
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


def test_streaming_decodes_every_event(tmp_path, monkeypatch):
    # Every event is decoded so that a malformed event after the first token fails
    # the request (stress finding GW-ST-03) instead of being logged as a success.
    decoded = []
    decode = gateway_app.decode_event

    def track(data):
        event = decode(data)
        decoded.append(event)
        return event

    monkeypatch.setattr(gateway_app, "decode_event", track)

    async def run():
        async with setup(tmp_path, delay=False) as (_, gateway, log_path):
            async with aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", json={"stream": True}) as response:
                    assert await response.read() == b"".join(stream_bytes(False))
            assert logs(log_path)[0]["output_tokens"] == N

    asyncio.run(run())
    assert len(decoded) == len(stream_bytes(False)) - 1  # every event except [DONE]
    assert decoded[1]["choices"][0]["text"] == "0"
    assert decoded[-1]["usage"]["completion_tokens"] == N


async def gateway_overhead_smoke(tmp_path, gateway_builder=create_app):
    body = {"model": "test-model", "max_tokens": N, "stream": True,
            "stream_options": {"include_usage": True}}
    count = 200

    async def wave(client, base):
        async def request():
            async with client.post(base + "/v1/completions", json=body) as response:
                assert response.status == 200
                assert (await response.read()).endswith(b"data: [DONE]\r\n\r\n")

        wall, cpu = perf_counter(), process_time()
        await asyncio.gather(*(request() for _ in range(count)))
        return (perf_counter() - wall) * 1000 / count, (process_time() - cpu) * 1000 / count

    async with setup(tmp_path, delay=False, timeout=10, gateway_builder=gateway_builder) as (upstream, gateway, _):
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=count)) as client:
            direct_wall, direct_cpu = await wave(client, upstream)
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=count)) as client:
            gateway_wall, gateway_cpu = await wave(client, gateway)
    return {"direct_wall_ms": direct_wall, "gateway_wall_ms": gateway_wall,
            "direct_cpu_ms": direct_cpu, "gateway_cpu_ms": gateway_cpu}


def test_gateway_overhead_smoke(tmp_path):
    asyncio.run(gateway_overhead_smoke(tmp_path))


def test_shape_metrics_use_upstream_usage_and_exact_requested_cap(tmp_path):
    async def run():
        async with setup(tmp_path, delay=False) as (_, base, path), aiohttp.ClientSession() as client:
            for group, probe, maximum in (("Tenant A", "0", 12), ("Tenant A", "1", 32), ("Tenant B", "0", None)):
                payload = {"model": "test-model", "stream": True}
                if maximum is not None:
                    payload["max_tokens"] = maximum
                async with client.post(base + "/v1/completions", json=payload,
                                       headers={"X-Group": group, "X-Probe": probe}) as response:
                    assert response.status == 200
                    await response.read()
            async with client.get(base + "/metrics") as response:
                metrics = [sample for family in text_string_to_metric_families(await response.text())
                           for sample in family.samples]
            return metrics, logs(path)

    samples, rows = asyncio.run(run())
    def read(name, labels):
        return [s.value for s in samples if s.name == name and s.labels == labels]
    group = {"group": "Tenant A", "probe": "0"}
    assert read("gateway_request_prompt_tokens_sum", group) == [7]
    assert read("gateway_request_output_tokens_sum", group) == [N]
    assert read("gateway_completed_requests_total", group) == [1]
    assert read("gateway_request_shapes_total", {**group, "shape": "7:12"}) == [1]
    assert read("gateway_request_shapes_total", {**group, "probe": "1", "shape": "7:32"}) == [1]
    assert not any(s.labels.get("group") == "Tenant B" for s in samples if s.name == "gateway_request_shapes_total")
    assert all("requested_max_tokens" not in row for row in rows)


@pytest.mark.parametrize("delay", [None, "0", "10"])
def test_gateway_test_delay(monkeypatch, caplog, tmp_path, delay):
    calls = []

    async def sleep(seconds):
        calls.append(seconds)

    if delay is None:
        monkeypatch.delenv("OPS_GATEWAY_TEST_DELAY_MS", raising=False)
    else:
        monkeypatch.setenv("OPS_GATEWAY_TEST_DELAY_MS", delay)
    monkeypatch.setattr(gateway_app, "sleep", sleep)

    async def run():
        async with serve(mock_app(delay=False)) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=tmp_path / "requests")
            async with serve(create_app(config)) as url, aiohttp.ClientSession() as client:
                for path in ("/v1/chat/completions", "/v1/completions"):
                    async with client.post(url + path, json={"model": "test"}) as response:
                        assert response.status == 200
                        await response.read()

    asyncio.run(run())
    assert calls == ([0.01, 0.01] if delay == "10" else [])
    warnings = [r for r in caplog.records if r.getMessage() == "TEST DELAY ACTIVE"]
    assert [r.levelname for r in warnings] == (["WARNING"] if delay == "10" else [])

def test_forward_cache_salt_unchanged(tmp_path):
    async def run():
        bodies = []
        async with setup(tmp_path, delay=False, received=bodies) as (_, gateway, _), aiohttp.ClientSession() as client:
            for streaming in (True, False):
                payload = {"model": "mock", "prompt": "test", "stream": streaming, "cache_salt": "arm:abcdef-1"}
                async with client.post(gateway + "/v1/completions", json=payload) as response:
                    assert response.status == 200
                    await response.read()
        assert [body["cache_salt"] for body in bodies] == ["arm:abcdef-1"] * 2

    asyncio.run(run())



def test_sse_events_chunked_crlf():
    from gateway.sse import Events
    ev = Events()
    chunks = [b'data: {"a": 1}\r', b'\n\r', b'\ndata: {"b": 2}\r\n\r\n']
    out = [item for c in chunks for item in ev.feed(c)]
    assert out == [b'{"a": 1}', b'{"b": 2}']


def test_sse_events_bare_cr_segments():
    from gateway.sse import Events
    ev = Events()
    chunks = [b'data: first\r\rdata: sec', b'ond\r\r']
    out = [item for c in chunks for item in ev.feed(c)]
    assert out == [b'first', b'second']


def test_sse_events_mixed_line_endings():
    from gateway.sse import Events
    ev = Events()
    payload = b'data: one\r\ndata: two\r\n\rdata: three\r\r'
    out = list(ev.feed(payload))
    assert out == [b'one\ntwo', b'three']


def test_config_digest_follows_the_files_and_not_the_tenant_keys(tmp_path):
    source = CONFIG.read_text(encoding="utf-8")
    slos = (CONFIG.parent / "slos.yaml").read_text(encoding="utf-8")
    (tmp_path / "gateway.yaml").write_text(source, encoding="utf-8")
    (tmp_path / "slos.yaml").write_text(slos, encoding="utf-8")
    first = load_config(tmp_path / "gateway.yaml")
    assert re.fullmatch("[0-9a-f]{12}", first.digest) and load_config(tmp_path / "gateway.yaml").digest == first.digest
    (tmp_path / "slos.yaml").write_text(slos + "# changed\n", encoding="utf-8")
    second = load_config(tmp_path / "gateway.yaml")
    assert second.digest != first.digest

    async def run():
        async with serve(create_app(replace(second, log_path=tmp_path / "log"))) as url, aiohttp.ClientSession() as session:
            async with session.get(url + "/metrics") as reply:
                return await reply.text()
    assert f'gateway_config_info{{digest="{second.digest}"}} 1.0' in asyncio.run(run())


def test_every_request_to_vllm_gets_a_new_connection(tmp_path):
    """vLLM closes idle connections after 5 s, also while it hangs; a request sent on one of them was lost (28 December)."""
    async def run():
        seen = []
        upstream_app = mock_app(delay=False)
        upstream_app.middlewares.append(web.middleware(lambda request, handler: (seen.append(id(request.transport)), handler(request))[1]))
        async with serve(upstream_app) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                for _ in range(3):
                    async with client.post(gateway + "/v1/completions", json={"stream": True}) as response:
                        assert response.status == 200
                        await response.read()
        return seen
    seen = asyncio.run(run())
    assert len(seen) == 3 and len(set(seen)) == 3
