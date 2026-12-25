# Ops Pre-flight Grafana demo

Requires Docker Compose on the laptop. From the repository root, run:

```sh
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml up --build -d
```

For extra synthetic tenant traffic, enable the optional `traffic` profile:

```sh
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml --profile traffic up --build -d
```

The profile sends the fairness workload through the demo gateway at one tenth
of the original arrival rate. The console reads the gateway request rate and
notifier incident gauge from Prometheus. An open demo incident can turn the
incident tile amber.

Open [Grafana](http://127.0.0.1:13000/) (it opens on the Fleet dashboard), [Jaeger traces](http://127.0.0.1:16686/) (service `ops-gateway`), the
[Fleet dashboard](http://127.0.0.1:13000/d/ops-fleet/ops-fleet) (hosts, GPU tier, SLOs, proactive alerts,
incidents, tenant usage), or the
[gateway dashboard](http://127.0.0.1:13000/d/ops-preflight-gateway/ops-pre-flight-7c-gateway).
[Prometheus targets](http://127.0.0.1:19090/targets) show the gateway and
mock vLLM scrapes. Published ports bind to laptop loopback. Grafana
uses anonymous viewer access and the mock and gateway endpoints stay within
the Compose network. Allow up to a minute for scrape history and alerts.

The demo continuously sends synthetic traffic through the production
gateway to `stress/mock_vllm.py`, with four request groups and a
periodically slowed group. The dashboard shows per-group p95 estimated from
TTFT and ITL histogram buckets, in-flight requests, and firing TTFT burn
alerts. The demo rules come from `monitoring/render_rules.py --compression
120` and retain the renderer's 30-second minimum window. They are
demonstration rules. The mock exports synthetic token counters and request
duration for the official dashboard. Panels that require other engine
metrics may have no data.

### Demo incidents

The synthetic ChatGPT Conversation workload deliberately slows down for the
first two minutes of each ten-minute cycle. Normal latency then returns, and
the existing TTFT burn rules can resolve without operator action. Prometheus
also loads the availability and predictive rules. Alertmanager forwards firing
and resolved alerts to the incident notifier.

The notifier uses its FileChannel only. It writes notifications to its Fleet
log and postmortems to `/tmp/ops-demo/postmortems/`. These are demo incidents
with a mock backend on CPU. Use [Alertmanager](http://127.0.0.1:19093/),
[open incidents](http://127.0.0.1:18010/incidents), and
[notifier metrics](http://127.0.0.1:18010/metrics) to follow the flow.
[Prometheus rules](http://127.0.0.1:19090/rules) shows the loaded rule groups.
All published ports bind to laptop loopback.

The open-incident gauge and MTTR update automatically. To populate MTTA,
copy an open incident ID from the incident endpoint and acknowledge it as a
demo operator. The alert will still resolve automatically.

```sh
curl -X POST http://127.0.0.1:18010/incidents/INCIDENT_ID/ack \
  -H 'Content-Type: application/json' -d '{"who":"demo operator"}'
```

### Fleet logs

The Fleet logs panel reads gateway request records, notifier notifications, and
mock backend access logs from Loki. The processes also emit these logs to the
container console. Gateway records retain `otel_trace_id` when tracing is active.
Grafana Alloy sends the files to Loki ([`config.alloy`](config.alloy)) and keeps its read
offsets in the `alloy-data` named volume.

The upstream dashboard is vendored byte-for-byte from
[vLLM v0.11.1](https://github.com/vllm-project/vllm/blob/v0.11.1/examples/online_serving/prometheus_grafana/grafana.json)
(Git blob `1c89d459383094f52b8848d9aa82ba04ff500d37`, [Apache-2.0](LICENSE-vLLM)).
Grafana provisions it beside the project dashboard and uses the same
Prometheus datasource for both.

![Gateway dashboard with synthetic laptop traffic](gateway-demo.png)

To stop the demo while retaining its containers:

```sh
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml stop
```
