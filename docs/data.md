# Data: what is kept, for how long, and how to back it up or delete it

No prompt or completion text is stored anywhere in this list. Tenant names are. If you name tenants after people, these files hold personal data.

| Data | Holds | Where | Kept |
|---|---|---|---|
| Request log | Per request: tenant, trace ID, model, token counts, timings, status | `log_path` in the Gateway configuration | For ever, unless `log_keep_days` is set. The deployment files in this repository set 30 days. |
| Audit log | Sign-ins, rejected requests, key reloads, the configuration at each start | `OPS_AUDIT_LOG`, for the Gateway and the Console | Six files of 64 MiB, then the oldest is lost ([settings](authentication.md#authentication-audit-and-file-backed-secrets)) |
| Incidents | Alerts, timelines, who acted | `state` of the notifier, SQLite | For ever |
| Postmortems | The timeline and a person's notes | `postmortems` of the notifier | For ever |
| Pre-flight verdicts | Proposed changes and what F2 said | The SQLite file given to `scripts/f2_gate.py` | For ever |
| Metrics | Counts and latencies by tenant | Prometheus | 7 days with `monitoring/stack.sh`, 15 days in the demo |
| Traces | Tenant, timings and status, no text | Jaeger | The demo keeps the last 20,000 in memory. A real deployment needs its own storage. |

## The request log

With `log_keep_days: 30`, the Gateway starts a new file at midnight UTC, renames yesterday's to `requests-2026-12-22.jsonl`, and deletes files older than 30 days. Make the [cost report](tenant_quotas.md#cost-by-tenant) before they go:

```bash
python -m gateway.cost requests-2026-12-*.jsonl requests.jsonl --rate <price of one GPU-hour> --currency INR --out out/cost
```

If the disk is full, the Gateway keeps serving, counts the lost rows and opens a ticket ([`GatewayRequestLogFailing`](runbooks/GatewayRequestLogFailing.md)).

## Which limits were in force?

Limits live in versioned files, so Git shows who changed them and why. The running Gateway shows which version it uses: the digest in `gateway_config_info`, and a `config_loaded` record in the audit log at every start. To find the commit that belongs to a digest, compare it with the digest of a checkout:

```bash
python -c "import sys; from gateway.app import load_config; print(load_config(sys.argv[1]).digest)" configs/gateway.yaml
```

## Backup and restore

Back up the incident store every day. Do not copy the file while the notifier runs, because a copy can catch half a write. This command is safe at any time:

```bash
python -c "import sqlite3, sys; sqlite3.connect(sys.argv[1]).backup(sqlite3.connect(sys.argv[2]))" out/incidents.sqlite incidents-backup.sqlite
```

To restore, stop the notifier, put the backup at the path in `state`, and start it. Incidents that opened since the backup come back if their alert is still firing, when Alertmanager repeats it (within 4 hours with this repository's settings). A test runs this command on a live store and restores from it.

The request log is the only record of today's token use. If you lose it and restart the Gateway, every tenant gets a new daily budget.

## Delete one tenant's data

1. Remove the tenant's keys. That works without a restart.
2. Remove its rows from the finished log files. Do it again after the next midnight for the current file.

   ```bash
   for file in requests-????-??-??.jsonl; do
     jq -c 'select(.group != "NAME")' "$file" > "$file.new" && mv "$file.new" "$file"
   done
   ```

3. Metrics and traces expire by themselves. Wait for the periods above.
4. The audit log is a hash chain, so a record cannot be removed without breaking it. Records leave when their file is rotated out.
5. Incidents and postmortems name the tenants they affected. Edit the postmortem by hand if you must.

Token counts in cost reports that you have already sent are outside this system.
