# Ops Pre-flight Grafana demo

Requires Docker Compose on the laptop. From the repository root, run:

```sh
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml up --build -d
```

Open [Grafana](http://127.0.0.1:13000/) (it opens on the Fleet dashboard), [Jaeger traces](http://127.0.0.1:16686/) (service `ops-gateway`), the
[Fleet dashboard](http://127.0.0.1:13000/d/ops-fleet/ops-fleet) (hosts, GPU tier, SLOs, proactive alerts,
incidents, tenant usage), or the
[gateway dashboard](http://127.0.0.1:13000/d/ops-preflight-gateway/ops-pre-flight-7c-gateway).
[Prometheus targets](http://127.0.0.1:19090/targets) show the gateway and
mock vLLM scrapes. Both published ports bind to laptop loopback. Grafana
uses anonymous viewer access and the mock and gateway endpoints stay within
the Compose network. Allow up to a minute for scrape history and alerts.

The demo continuously sends synthetic traffic through the production
gateway to `stress/mock_vllm.py`, with four request groups and a
deliberately slow group. The dashboard shows per-group p95 estimated from
TTFT and ITL histogram buckets, in-flight requests, and firing TTFT burn
alerts. The demo rules come from `monitoring/render_rules.py --compression
120` and retain the renderer's 30-second minimum window. They are
demonstration rules. The mock exports synthetic token counters and request
duration for the official dashboard. Panels that require other engine
metrics may have no data.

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
