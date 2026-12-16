# Predictive alert replay on DGX telemetry

**Verdict: INCONCLUSIVE.** No rule fired, so this replay establishes no warning lead time.

## Input | MEASURED

Read-only DGX host (node) and NVML telemetry was sent by Prometheus remote write to Grafana Cloud and exported with [`scripts/export_gc_metrics.py`](../../scripts/export_gc_metrics.py). [Telemetry scope](real_telemetry.md) and [export procedure](grafana_export_runbook.md).

- UTC range: `2026-12-15T11:24:00Z` to `2026-12-16T13:24:00Z`
- Query step: 60 s
- Rows: 2,989,315

Metrics present:

- `node_cpu_seconds_total`
- `node_filesystem_avail_bytes`
- `node_filesystem_size_bytes`
- `node_memory_MemAvailable_bytes`
- `node_memory_MemTotal_bytes`
- `node_network_receive_bytes_total`
- `node_network_transmit_bytes_total`
- `nvml_gpu_utilization_percent`
- `nvml_memory_total_bytes`
- `nvml_memory_used_bytes`

The export contains no `vllm:` metrics. The export CSV remains local.

## Replay | MODELED

Exact output from [`scripts/eval_predictive_alerts.py`](../../scripts/eval_predictive_alerts.py):

```json
{
  "label": "MODELED",
  "hours_covered": 26.0,
  "eligible_series_hours": {
    "HostDiskWillFillIn4h": 1375.9166666666667,
    "HostMemoryWillExhaustIn1h": 25.516666666666666,
    "KVCacheWillSaturateIn10m": 0.0
  },
  "fired": [],
  "false_alarms": 0,
  "unknown_outcomes": 0
}
```

## Limits

`KVCacheWillSaturateIn10m` remains unverified because there was no vLLM scrape. Memory coverage amounts to about one series over the window, at 25.5 eligible series-hours. With no firings to adjudicate, zero false alarms is weak negative-control evidence from a quiet host. The B200 backtest's 25 false alarms still stand. [B200 backtest](f2_backtest.md) · [Separate SYNTHETIC lead-time tests](../proactive_ops.md)
