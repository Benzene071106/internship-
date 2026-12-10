# Recorder and incident receiver integration

This review combines recorder candidate 779fe44 (IN-21) and incident candidate 16237d4 (IN-22). Both previous branch heads remain available for independent review.

A real loopback POST uses the incident receiver's Alertmanager webhook contract. The receiver persists each delivery, folds duplicate alerts into the same incident, and builds a draft timeline. The recorder can now store the webhook receipts as Parquet logs and expose them in DuckDB alongside replay and host telemetry.

```bash
python -m monitoring.incidents --db incidents.sqlite3 export-alerts --with-receipt-id > alerts.jsonl
python -m recorder --out analysis/run-data ingest --kind alerts --run-id run01 --input alerts.jsonl
python -m recorder --out analysis/run-data query "SELECT receipt_id, alert_name, status, trace_id FROM alert_signals ORDER BY receipt_id"
```

Use a stable run ID for the same incident database and replay. Export separate incident databases under separate run IDs. The incident timeline's receipt field links to the receipt_id column in alert_receipts and alert_signals. The original export format still works for detection scoring and for importing legacy captures whose receipt ID is unavailable.

The alert_signals view emits one row per alert in a delivery. If the alert supplies a trace_id, use run_id and trace_id to join to trace_links. For aggregate signals, join metric_minutes by run, service and time window for context. This time association alone cannot establish a cause. Copy a run-scoped capture for correlation so unrelated alerts do not enter the same run.

Synthetic tests exercise duplicate HTTP deliveries at the same timestamp, incident resolution after reopening the SQLite store, legacy export input, invalid webhooks, a truncated copied line, re-ingest idempotency, cross-run trace isolation and the aggregate host join. Live work still needs an Alertmanager capture from one reviewed replay, real label/time alignment, count reconciliation, and a storage and ingestion timing check. Ingestion and DuckDB analysis run on the copied artifacts.

In Windows PowerShell 5.1, export with an explicit UTF-8 encoding:

```powershell
python -m monitoring.incidents --db incidents.sqlite3 export-alerts --with-receipt-id | Set-Content -Encoding utf8 alerts.jsonl
```

The combined focused suite passed all 13 tests in 4.59 s. The two end-to-end tests passed ten independent runs (20 passes). Full Windows pytest reported 163 passed, 1 skipped and three pre-existing burn-rule failures. See the [raw pytest log](telemetry-incident-windows-pytest.txt).
