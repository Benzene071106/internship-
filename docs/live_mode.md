# Live operator metrics

From the repository root on the serving host:

```sh
python -m live.live_stream --gateway http://127.0.0.1:8001 --vllm http://127.0.0.1:8000 --out live/metrics.jsonl --window 10
```

Use `--frames 12` for a two-minute capture. Use a fresh output file. Each
JSONL frame is flushed after writing. The collector sends only GET requests
to the two `/metrics` endpoints and runs outside the request path.

Live frames use the replay frame fields with `source: "live"` and a
`stale` flag. The opening scrape establishes the counter baseline.
`req_s` is completed, non-probe gateway requests per second across status
labels. TTFT and ITL p95 are millisecond estimates interpolated from
non-probe histogram bucket deltas. A missing histogram, absent baseline,
counter reset, bucket change, or empty histogram yields null where applicable.
A failed or stale scrape marks the frame stale, invalidates metrics that
depend on that scrape, and leaves the other endpoint's fresh values usable.
After an outage, rates resume once two consecutive scrapes are available.
Explicitly timestamped samples older than one window are stale.

KV occupancy is a gauge. The group KV field requires an unambiguous,
fresh, group-labelled vLLM gauge. The stock server and the laptop mock
do not attribute KV occupancy to groups, so their group KV fields are null.
The shared instance gauge cannot establish tenant attribution.

Live mode uses the shared burn-rate rules at real time speed and requires
observed coverage for both rule windows. Burn fractions use the whole
scrape windows covering each horizon, which can include up to one extra
scrape interval at the start. F4 forecasts use up to 60 consecutive
windows per group and clear a group's history when its inputs are missing.
Both use only data observed so far. The default alert rules have windows
longer than the two-minute sample below.

The original two-minute capture predates joint shape metrics, so it has
no shape mixes or F3 attribution. The updated gateway and model inputs
are documented under [live shape metrics](live_shape_metrics.md).

[Two-minute laptop capture](live_mode_sample.jsonl) from the real gateway
serving the synthetic Grafana demo workloads against the stress mock.

The operator app reads `live/metrics.jsonl` and selects its banner from each
frame's `source`. A frame with `source: "live"` shows "LIVE — gateway and vLLM
scrape", or "LIVE — STALE: gateway or vLLM not ready" when the frame has
`stale: true`. Every other frame, including a missing or unknown source, keeps
"REPLAY — not live GPU traffic", so the app never labels traffic live without
a live frame. The sample-data warning is shown independently of the source.
