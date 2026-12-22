"""Gateway tracing: spans, context propagation and log correlation; no-op when off."""
import asyncio
from dataclasses import replace

import aiohttp
import pytest

pytest.importorskip("opentelemetry.sdk")
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from gateway import tracing
from gateway.app import create_app, load_config
from tests.test_gateway import CONFIG, logs, mock_app, serve


def traced(tmp_path, requests, received_headers):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    async def run():
        upstream_app = mock_app(delay=False)

        @aiohttp.web.middleware
        async def capture(request, handler):
            received_headers.append(dict(request.headers))
            return await handler(request)

        upstream_app.middlewares.append(capture)
        async with serve(upstream_app) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, timeout_s=2,
                             log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config, tracer_provider=provider)) as gateway, \
                    aiohttp.ClientSession() as client:
                for body, headers in requests:
                    async with client.post(gateway + "/v1/completions", json=body, headers=headers) as response:
                        await response.read()

    asyncio.run(run())
    return exporter.get_finished_spans()


def test_request_creates_server_and_upstream_spans(tmp_path):
    received = []
    spans = traced(tmp_path, [({"model": "test-model"}, {"X-Group": "lab"})], received)
    by_name = {span.name: span for span in spans}
    server, upstream = by_name["gateway.proxy"], by_name["gateway.upstream"]
    assert server.kind == SpanKind.SERVER and upstream.kind == SpanKind.CLIENT
    assert upstream.parent.span_id == server.context.span_id
    assert server.attributes["ops.group"] == "lab" and server.attributes["http.status_code"] == 200
    assert server.attributes["ops.output_tokens"] == 3 and server.attributes["ops.ttft_s"] > 0
    assert [event.name for event in upstream.events] == ["first_token"]
    # The upstream receives the upstream span's context.
    trace_id = format(server.context.trace_id, "032x")
    assert received[0]["traceparent"].split("-")[1] == trace_id
    assert received[0]["traceparent"].split("-")[2] == format(upstream.context.span_id, "016x")
    # The request log links to the trace.
    assert logs(tmp_path / "requests.jsonl")[0]["otel_trace_id"] == trace_id


def test_incoming_traceparent_is_continued(tmp_path):
    parent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    spans = traced(tmp_path, [({"model": "test-model"}, {"traceparent": parent})], [])
    server = next(span for span in spans if span.name == "gateway.proxy")
    assert format(server.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"
    assert format(server.parent.span_id, "016x") == "b7ad6b7169203331"


def test_upstream_error_marks_spans_failed(tmp_path):
    spans = traced(tmp_path, [({"model": "error"}, {})], [])
    server = next(span for span in spans if span.name == "gateway.proxy")
    assert server.status.status_code == StatusCode.ERROR
    assert server.attributes["http.status_code"] == 500


def test_rejected_request_has_no_upstream_span(tmp_path):
    spans = traced(tmp_path, [("not an object", {})], [])
    assert [span.name for span in spans] == ["gateway.proxy"]
    assert spans[0].attributes["http.status_code"] == 400


def test_setup_is_off_without_endpoint():
    assert tracing.setup_from_env({}) is False


def test_without_provider_log_has_no_otel_id(tmp_path):
    # No SDK provider installed globally: the API's no-op tracer records nothing.
    async def run():
        async with serve(mock_app(delay=False)) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, timeout_s=2,
                             log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config)) as gateway, aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", json={"model": "test-model"}) as response:
                    assert response.status == 200

    asyncio.run(run())
    assert "otel_trace_id" not in logs(tmp_path / "requests.jsonl")[0]


def test_latency_exemplars_name_the_trace_in_openmetrics_only(tmp_path):
    provider = TracerProvider()
    accept = {"prometheus": "application/openmetrics-text;version=1.0.0;escaping=allow-utf-8;q=0.6,text/plain;version=0.0.4;q=0.3",
              "browser": "*/*"}

    async def run():
        async with serve(mock_app(delay=False)) as upstream:
            config = replace(load_config(CONFIG), upstream_url=upstream, log_path=tmp_path / "requests.jsonl")
            async with serve(create_app(config, tracer_provider=provider)) as gateway, aiohttp.ClientSession() as client:
                async with client.post(gateway + "/v1/completions", json={"prompt": "x"}) as response:
                    await response.read()
                found = {}
                for name, header in accept.items():
                    async with client.get(gateway + "/metrics", headers={"Accept": header}) as response:
                        found[name] = response.headers["Content-Type"], await response.text()
                return found
    found = asyncio.run(run())
    trace_id = logs(tmp_path / "requests.jsonl")[0]["otel_trace_id"]
    content_type, text = found["prometheus"]
    assert content_type.startswith("application/openmetrics-text") and text.endswith("# EOF\n")
    for metric in ("ttft", "itl", "e2e"):
        assert any(line.startswith(f"gateway_{metric}_seconds_bucket") and f'# {{trace_id="{trace_id}"}}' in line
                   for line in text.splitlines())
    content_type, text = found["browser"]
    assert content_type.startswith("text/plain") and trace_id not in text
    assert "gateway_ttft_seconds_bucket" in text
