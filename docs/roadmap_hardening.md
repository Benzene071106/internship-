# Hardening roadmap (ROADMAP, NOT IMPLEMENTED)

Nothing in this document is built. It lists what a production deployment still needs, based on a read of the code and compose files on `main`. Effort: S under a day, M a few days, L a week or more.

| Area | Current state in this repo | Change needed | Effort |
|---|---|---|---|
| Tenant identity | The gateway reads the tenant from the `X-Group` request header (`gateway/app.py`, `proxy`). Any client can set any value, so caps and budgets can be evaded or charged to another tenant. | Authenticate callers (API key or JWT) at the gateway and derive the group from the credential, not the header. Reject requests with a mismatching `X-Group`. | M |
| Console and gateway access | Gateway binds `127.0.0.1`. The Ops Console binds `CONSOLE_HOST` (default `127.0.0.1`; the demo compose sets `0.0.0.0` inside the container and publishes only on `127.0.0.1:13001`). There is no login. | Put both behind an authenticating reverse proxy or add a bearer-token check. Keep loopback publishing for the demo. | M |
| Console actions | The Console writes an audit row per verdict to SQLite (`CONSOLE_AUDIT`). Actors are not authenticated, so audit identity is self-declared. | Bind the actor to the authenticated user. | S after auth |
| Container users | `monitoring/demo/Dockerfile` has no `USER`, so the demo containers run as root, with the repo mounted read-only. | Add a non-root `USER`, drop capabilities, set `read_only: true` and a tmpfs for `/tmp`. | S |
| Alert delivery | Alertmanager sends to a local webhook notifier only (`monitoring/alertmanager.yml`, `monitoring/demo/alertmanager.yml`). Watchdog heartbeat is a stub unless `OPS_HC_URL` is set. | Add a Slack or email receiver using `slack_api_url_file` or an SMTP secret file, a paging route for `severity=page`, and an inhibit rule. Test with `amtool`. | S |
| Transport security | All service traffic is plain HTTP on loopback. | Terminate TLS at a reverse proxy; use TLS for remote-write to Grafana Cloud (already HTTPS). | S |
| Secrets | The Grafana read token is read from a file (`PROM_PASSWORD_FILE`) and is never committed. The Grafana read token created for the offline export should be deleted after use. | Keep secrets in files or a secret manager; add a CI secret scan. | S |
| Data retention and privacy | The gateway log records `group`, token counts and latencies, not prompt text. | Define a retention period and rotation for `gateway.jsonl` and the audit database. | S |
| Rate limiting at the edge | The burst cap rejects excess requests with HTTP 429 and cuts protected-tenant TTFT on the T4 test but raises inter-token and end-to-end latency ([evidence](evidence/t4_fairness.md)). It is not a priority scheduler. | Add per-tenant priority scheduling in the engine or a queueing layer before claiming latency fairness. | L |
| High availability | One gateway, one Prometheus, one Alertmanager, one Console. | Run two gateway replicas behind a load balancer, Prometheus with remote-write plus a second replica or Mimir, Alertmanager in cluster mode. | L |
| Multi-cluster | One fleet view over one datasource. | Federate per-cluster Prometheus into a global view; label every series with `cluster`; extend the twin lock per hardware type. | L |
| Hardware coverage | The twin is fitted on one B200 sweep (CANDIDATE) and refitted on a T4; neither generalises without a refit. | Refit per hardware and model, keep the validity gate (concurrency above KV capacity returns RISKY), re-run the held-out backtest. | M |

## What would be done first

1. Authenticated tenant identity at the gateway (the largest gap for the governance claim).
2. Non-root containers and a real Alertmanager receiver (both small).
3. Retention rules and a CI secret scan.
