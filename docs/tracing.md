# Gateway tracing (OpenTelemetry)

Tracing is optional. Install the extra and point the gateway at any OTLP/HTTP
receiver (Jaeger, Tempo, an OpenTelemetry Collector):

```bash
pip install -e ".[tracing]"
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 python -m gateway --config configs/gateway.yaml
```

Without the extra or without `OTEL_EXPORTER_OTLP_ENDPOINT`, tracing is off and
the gateway behaves exactly as before (tested with and without the packages).

Each proxied request produces:

- a SERVER span `gateway.proxy` with the group, probe, route, HTTP status,
  TTFT, end-to-end time and token counts; failed requests are marked ERROR;
- a CLIENT child span `gateway.upstream` with a `first_token` event, for
  requests that reach the upstream.

An incoming W3C `traceparent` is continued, and the upstream span's context is
forwarded to vLLM, so a traced backend joins the same trace. The request log
gains `otel_trace_id`, which links a log line to its trace; the existing
`X-Trace-Id` header and `trace_id` field are unchanged.

In the Compose demo (`monitoring/demo`), the gateway exports to Jaeger; open
<http://127.0.0.1:16686/> and pick the `ops-gateway` service.
