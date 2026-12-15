# Drills (mock backend, CPU)

MTTD is injection to firing. Notify is firing to FileChannel. MTTR is injection to incident resolution.

Scrape and evaluation intervals are both **15 s**. GatewayTTFTBurn uses the existing page expression with drill-scaled 60 s / 30 s windows, a 1 s TTFT bucket, and the existing page burn threshold. A hang can produce no successful TTFT samples. Detection timeout is 65 s after fault setup.

| Fault | Result | MTTD (s) | Time to notify (s) | MTTR (s) |
|---|---|---:|---:|---:|
| backend-down | FIRED | 38.363 | 0.012 | 98.389 |
| latency | FIRED | 28.537 | 0.008 | 43.545 |
| errors | FIRED | 33.112 | 0.008 | 93.133 |
| hang | MISSED | — | — | — |
| tenant-flood | FIRED | 6.664 | 0.007 | 21.673 |
| exporter-down | FIRED | 17.429 | 0.013 | 32.436 |

## Signals

Backend-down and errors use the gateway failed-request rate. Tenant-flood uses the gateway tenant inflight gauge. Exporter-down uses Prometheus's scrape health for an exporter fixture.
