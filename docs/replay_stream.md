# Operator playback stream

Run the normal FIT replay through the gateway. After the run produces its request and event files, use the saved run directory and the gateway request log covering that run:

```bash
python -m live.replay_stream --run runs/fit-replay --gateway-log runs/fit-replay/gateway.jsonl
```

The command writes `live/metrics.jsonl` with a flush per 10-second frame. An incomplete final window uses its actual length. `--instant` exports the same deterministic frames without pacing. Existing output files are preserved. This is a playback of a captured run, and every frame has `source: replay`. No held-out replay is loaded.

Request rate counts sent requests in each window. Gateway TTFT and p95 of per-request mean ITL appear in the completion window, with client/gateway trace IDs paired. Shed requests do not count as sent. Probes are excluded. An optional `--signals` JSONL file can supply snapshots with Unix-second `ts` and any of `alerts`, `gate`, `blame`, `trend`, or per-group `group_kv`. A snapshot becomes visible as of its timestamp. Missing data stays null or an empty alert list. No hardware forecast or per-tenant KV allocation is inferred.

The operator app consumes the JSONL only after integration review. Synthetic fixture tests cover cadence, partial windows, causal visibility, mandatory source labels, and the standalone CLI.

## Generate operator signals

```bash
python -m live.signals --run runs/fit-replay --gateway-log runs/fit-replay/gateway.jsonl --out out/signals.jsonl
python -m live.replay_stream --run runs/fit-replay --gateway-log runs/fit-replay/gateway.jsonl --signals out/signals.jsonl --instant
```

The producer applies the existing rendered two-window burn rules to completed gateway observations. A rule with an incomplete horizon is unknown. The repository currently contains TTFT burn rules; ITL contributes to the trend where available. Watchdog firing and per-group KV usage cannot be derived from a recorded request log. Optional `--f2-serving` supplies a JSON object with independently reviewed and observed configurations under `reviewed` and `observed`. It requires a SQLite `--audit` path. Mixed shapes produce UNKNOWN because the F2 model accepts one shape. Optional `--f3-mechanism` points to the fitted twinpipe mechanism. Blame shares are modeled fractions of SLO excess, with null for missing or unattributable cases. Forecasts only see the window prefix ending at their own timestamp.
