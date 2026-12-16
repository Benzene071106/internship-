# Predictive alert replay on DGX telemetry

**Verdict: INCONCLUSIVE.** No alert fired, so this replay establishes no warning lead time.

**Input: MEASURED.** DGX host and read-only NVML telemetry exported from Grafana Cloud from `2026-12-15T11:24:00Z` through `2026-12-16T13:24:00Z` at a 60 s query step. The UTC bounds and step come from the exported CSV. [Telemetry scope](real_telemetry.md) ? [Export and replay procedure](grafana_export_runbook.md)

**Replay: MODELED.** Summary from `predictive_replay.json`, with series-hours rounded to one decimal place.

```text
hours_covered: 26.0
eligible_series_hours:
  disk: 1375.9
  memory: 25.5
  KV: 0.0
fired: []
false_alarms: 0
unknown_outcomes: 0
```

The export covers a quiet host interval for these guarded rules, with roughly 1 eligible memory series across the window. There was no vLLM scrape, so the KV rule remains unverified. With no firings, the false-alarm and unknown-outcome counts say nothing about alert quality under pressure. This replay does not offset the separate [B200 backtest](f2_backtest.md). The [synthetic lead-time tests](../proactive_ops.md) remain separate evidence.
