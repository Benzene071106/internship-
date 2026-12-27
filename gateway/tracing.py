"""Optional OpenTelemetry tracing for the gateway.

Tracing is off unless the OpenTelemetry packages are installed (extra
``tracing``) and ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set. When off, every helper
here is a no-op and the gateway behaves exactly as without tracing.

Each proxied request gets a SERVER span ``gateway.proxy`` with a CLIENT child
``gateway.upstream``. The W3C ``traceparent`` header is read from the client
and forwarded to the upstream, so a traced vLLM joins the same trace. The
OpenTelemetry trace id is also written to the request log as ``otel_trace_id``,
which links a log line to its trace.
"""
from __future__ import annotations

import logging
import os

try:
    from opentelemetry import propagate, trace
    from opentelemetry.trace import SpanKind, Status, StatusCode
except ImportError:  # tracing extra not installed
    trace = None

SERVICE = "ops-gateway"
_log = logging.getLogger(__name__)


def available():
    return trace is not None


def setup_from_env(environ=os.environ):
    """Install an OTLP exporter when the endpoint is configured. Returns True if enabled."""
    if trace is None or not environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        _log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but the tracing extra is not installed")
        return False
    name = environ.get("OTEL_SERVICE_NAME", SERVICE)
    provider = TracerProvider(resource=Resource.create({"service.name": name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _log.info("OpenTelemetry tracing enabled for %s", name)
    return True


class RequestTrace:
    """Spans for one proxied request. All methods are safe when tracing is off."""

    def __init__(self, headers, route, group, probe, provider=None):
        self.server = self.upstream = None
        if trace is None:
            return
        tracer = (provider or trace.get_tracer_provider()).get_tracer("gateway")
        self._tracer = tracer
        self.server = tracer.start_span(
            "gateway.proxy", context=propagate.extract(dict(headers)), kind=SpanKind.SERVER,
            attributes={"http.route": route, "ops.group": group, "ops.probe": probe})

    @property
    def otel_trace_id(self):
        if self.server is None or not self.server.is_recording():
            return None
        return format(self.server.get_span_context().trace_id, "032x")

    def start_upstream(self, url):
        """Start the CLIENT span and return headers that carry its context upstream."""
        if self.server is None:
            return {}
        if self.upstream is not None:  # The previous replica refused the connection.
            self.upstream.set_status(Status(StatusCode.ERROR, "refused"))
            self.upstream.end()
        self.upstream = self._tracer.start_span(
            "gateway.upstream", context=trace.set_span_in_context(self.server), kind=SpanKind.CLIENT,
            attributes={"http.url": url})
        carrier = {}
        propagate.inject(carrier, context=trace.set_span_in_context(self.upstream))
        return carrier

    def first_token(self):
        if self.upstream is not None:
            self.upstream.add_event("first_token")

    def finish(self, record):
        if self.server is None:
            return
        attributes = {"http.status_code": record.get("http_code"), "ops.status": record.get("status"),
                      "ops.trace_id": record.get("trace_id"), "ops.ttft_s": record.get("ttft_s"),
                      "ops.e2e_s": record.get("e2e_s"), "ops.prompt_tokens": record.get("prompt_tokens"),
                      "ops.output_tokens": record.get("output_tokens")}
        attributes = {k: v for k, v in attributes.items() if v is not None}
        failed = record.get("status") != "ok"
        for span in (self.upstream, self.server):
            if span is None:
                continue
            if span is self.server:
                span.set_attributes(attributes)
            if failed:
                span.set_status(Status(StatusCode.ERROR, f"http {record.get('http_code')}"))
            span.end()
