# Ops Console

One page for operations and the causal twin: status, fleet and B200 telemetry with projections,
serving SLOs, the F1/F2 twin (curves and what-if verdicts), F3/F4 status, alerts, incidents and tenants.

```bash
python -m console.keys new operator --file ~/.ops-console-keys   # prints the key once
export OPS_CONSOLE_KEYS_FILE=~/.ops-console-keys
python -m console.server        # http://127.0.0.1:13001, reads PROM_URL (default http://127.0.0.1:9090)
```

Sign in at `/login` with the printed key. Without a key file every page returns 401.

In the Compose demo it runs as the `console` service on <http://localhost:13001>. It makes a new
operator key on every start: `docker compose -f monitoring/demo/compose.yml logs console`.

**Real DGX data (Grafana Cloud).** The DGX pushes host and read-only NVML GPU metrics to Grafana Cloud.
Point the console at it with a *read* token kept in a file on your machine (never in the repo):

```bash
PROM_URL=https://prometheus-prod-43-prod-ap-south-1.grafana.net/api/prom \
PROM_USER=3855663 PROM_PASSWORD_FILE=~/.grafana_read_token python -m console.server
```

The token is read server-side only; the browser never receives it.

Every card shows where its numbers come from: **live** (Prometheus now), **model** (the locked F1
twin fitted on the historical B200 sweep), **synthetic** (demo fixture) or **not connected**.
Missing sources are shown as not connected, never filled in. F2 verdicts use the same
`twinloop.f2_preflight.evaluate` as the CI gate.

The **Twin Studio** compares Gateway policies for several teams and holds their approval: [policies and model life cycle](twin_lifecycle.md).
