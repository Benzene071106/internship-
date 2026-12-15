# Real DGX B200 telemetry, 15 Dec 2026

From 15 Dec the DGX runs node_exporter and the read-only NVML exporter (`exporter/nvml_exporter.py`:
NVML counters only, no CUDA context, no GPU memory). A local Prometheus on the DGX scrapes both and
remote-writes to Grafana Cloud, where the Fleet dashboard reads them live. The GPU load shown belongs to
another user's job on the shared card.

**NVML exporter output** (DGX, about 09:46 UTC):

| Metric | Value |
|---|---|
| `nvml_power_watts` | 474.926 |
| `nvml_temperature_celsius` | 43.0 |
| `nvml_memory_used_bytes` | 6.3861751808e10 |
| `nvml_gpu_utilization_percent` | 98.0 |

**Remote write to Grafana Cloud** (Prometheus `/metrics` on the DGX). The first token was a read-only
token and every sample was rejected with HTTP 401; after replacing it with a `metrics:write` token, the
failed count stopped growing:

| Reading | `samples_failed_total` | `samples_total` |
|---|---:|---:|
| First | 284985 | 383309 |
| 60 s later | 284985 | 419049 |

That is 35740 samples delivered in 60 s with no new failures.
