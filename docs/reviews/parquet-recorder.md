# Offline telemetry recorder for IN-21

Install the optional recorder dependencies with `pip install ".[recorder]"` in a laptop analysis environment. The extra adds PyArrow and DuckDB. The recorder runs on copies of telemetry files and has no runtime connection to vLLM, the gateway or alert delivery.

Use the same run ID for files from one replay. Copy the gateway log for that run, rather than a shared log containing several replays. Keep the actual run ID, source commit and file checksums with the copied evidence.

```bash
python -m recorder --out analysis/run-data ingest --kind gateway --run-id run01 --input gateway.jsonl
python -m recorder --out analysis/run-data ingest --kind events --run-id run01 --input events.jsonl
python -m recorder --out analysis/run-data ingest --kind replay --run-id run01 --input requests.jsonl --replay-events events.jsonl
python -m recorder --out analysis/run-data ingest --kind prometheus --run-id run01 --input gateway-metrics.json
python -m recorder --out analysis/run-data ingest --kind host --run-id run01 --input nvml-metrics.json
python -m recorder --out analysis/run-data query "SELECT run_id, trace_id, replay_rows, gateway_rows FROM trace_links"
```

The metrics and host inputs use Prometheus HTTP API query or query_range response JSON. Save one bounded query per export. Choose the service and metric name in the export, or preserve the original series labels. Reported times use Unix seconds and partitions use UTC hours. Replay records derive approximate wall time from replay_start plus the client send offset, or the scheduled offset for unsent requests. Use run ID and trace ID for exact request correlation. Aggregate samples keep trace_id null.

## Dataset and DuckDB views

- `logs` contains gateway request records and replay change events. `traces` contains replay request records.
- `metrics` and `host` contain numeric samples, with original series labels encoded as JSON.
- `trace_links` joins gateway and replay records by run and trace ID. It surfaces unmatched IDs and row counts. If either source has conflicting records, that side's payload and timestamp are null.
- `metric_minutes` aggregates samples by minute, service, group and series. Join by run and minute for time context. A null group identifies a shared signal. Mean raw samples are descriptive, including when the underlying series is a counter. Use a rate export for rates.

```sql
SELECT t.run_id, t.trace_id, m.service, m.metric, m.samples, m.mean_sample
FROM traces t
JOIN metric_minutes m
  ON t.run_id = m.run_id
 AND floor(t.ts / 60) * 60 = m.minute_ts
 AND (m."group" IS NULL OR m."group" = t."group")
WHERE t.trace_id IS NOT NULL;
```

## Retries and verification

Each ingestion prints inserted, duplicate and skipped counts. Reuse the same run ID to retry a partial copy. The recorder collapses identical normalized rows, skips malformed or nonfinite records, serializes writers, and replaces each Parquet partition atomically. An interrupted write leaves the prior partition readable. Partitions already committed are safe to re-ingest. A hard process kill may leave an unused temporary file. Read after ingestion for a consistent view across partitions. One partition is merged in memory, so keep exports and individual run/hour partitions reasonably sized until tested against production volumes.

The laptop tests use synthetic gateway/replay logs and Prometheus responses. Live validation still needs copied files from one reviewed DGX replay, a count reconciliation against the sources, and verification of real series names, timestamps and trace join coverage. Measure storage size and ingestion duration on that copy before planning periodic ingestion. No work is required on the serving process for the offline conversion.
