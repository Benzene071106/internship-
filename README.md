# Ops Pre-flight

Operations for a shared LLM server. A gateway sits in front of vLLM, knows which team sent each request, and limits it. Everything it sees goes to metrics, traces and logs. Alerts open incidents and page a person. Before you change a limit or a model setting, a twin of the server predicts what users would notice.

It was built by two students for one DGX B200 that several teams share. It is not a product: read [what is proven and what is not](#what-is-proven) first.

```mermaid
flowchart LR
  T[Teams] -->|key or OIDC token| G[Gateway<br/>limits, routing, request log]
  G --> V1[vLLM]
  G --> V2[vLLM]
  G & V1 & V2 & X[GPU and host exporters] --> P[Prometheus rules]
  B[Synthetic probe] --> G
  P --> A[Alertmanager] --> N[Notifier<br/>incidents, escalation] --> O((On call))
  G -.->|traces, logs| J[Jaeger, Loki]
  P & J --> D[Grafana]
  P --> C[Ops Console]
  M[Twin: F1 curves, F2 pre-flight, F3 blame] -.->|advice only| C
```

Nothing on the request path or the paging path depends on the twin. [How it fits together, and what happens when a part dies](docs/architecture.md)

## Try it on a laptop

You need Docker. There is no GPU: a mock stands in for vLLM, so every number you see is **synthetic**.

```bash
docker compose -p ops-preflight-demo -f monitoring/demo/compose.yml up --build -d
```

Open [Grafana](http://127.0.0.1:13000/). For two minutes in every ten, one tenant becomes slow, an incident opens, and it resolves again. [What to look at](monitoring/demo/README.md) · [A 15-minute walkthrough](docs/demo_script.md)

## What it does

| Area | What works | Read more |
|---|---|---|
| **Access** | API keys and OIDC tokens for tenants. Keys and single sign-on for the Console. Audit log. | [Authentication](docs/authentication.md) · [OIDC](docs/oidc.md) · [Security plan](docs/security_plan.md) · [Threat model](docs/threat_model.md) · [Secrets](docs/secrets.md) · [Supply chain](docs/supply_chain.md) · [Stored data](docs/data.md) |
| **Limits and cost** | Requests in flight, requests and tokens per minute, tokens per day. GPU cost by tenant. | [Tenant limits](docs/tenant_quotas.md) |
| **Observability** | Metrics, traces and logs linked by one trace ID. GPU health with XID and memory errors. Dashboards as code. | [Tracing](docs/tracing.md) · [Dashboard guide](docs/dashboard_guide.md) · [Console](docs/console.md) |
| **Alerts and incidents** | Every alert has a runbook, and some watch the data itself. Incidents survive restarts, follow an on-call schedule, and list what changed just before. A repair waits for a second person's approval. | [Alerts](docs/alerts.md) · [Incidents](docs/incident_lifecycle.md) · [On call](docs/on_call.md) · [Repairs](docs/remediation.md) |
| **Several replicas** | Least-busy routing. New requests move away from a dead replica. Kubernetes manifests tested on kind. | [From one GPU to one cluster](docs/kubernetes.md) |
| **Twin** | Predicts latency under a proposed limit, and checks proposals in CI. | [Pre-flight](docs/f2_preflight.md) · [twinpipe](docs/twinpipe.md) |

## What is proven

Each number is labelled **measured**, **synthetic** or **modeled**. Model tests are written down before they run and scored once, and failures stay on the page.

| Claim | State | Evidence |
|---|---|---|
| A cap on one flooding team protects another team's latency | **Measured** on the B200 with Qwen3-32B-FP8, three launches with distinct prompts | [Fairness](docs/evidence/dgx_fairness_distinct.md) |
| F1 predicts first-token latency on request shapes it has not seen | **Passed** on the B200, for one GPU, model and configuration | [F1](docs/evidence/f1_clean_confirmation.md) |
| F2 tells safe changes from risky ones | **Not proven.** It missed no breach in the backtest but raised many false alarms, and its second version failed a new B200 test. | [Results](docs/RESULTS.md#twin-features) · [Readiness](docs/readiness.md) |
| F3 names the team that causes the slowdown | **Mixed.** One preregistered version passed and others failed. | [Results](docs/RESULTS.md#twin-features) |
| F4 forecasts trouble early | **No.** Negative result. | [F4](docs/f4_v2_results.md) |
| Alerts page for real faults and stay quiet otherwise | **Mixed, measured on a mock.** The first rules missed 2 of 7 faults. The changed ones caught all 14, with one false page, but paged too often for one of the two sets. Not yet run on a GPU. | [Fault scorecard](docs/scorecard.md) |
| No page is lost, and the books are right, while parts are killed | **Simulated**, on one machine with stand-ins for vLLM, Slack and Jira | [Incident drill](docs/evidence/incident_drill.md) · [Platform test](docs/platform_test.md) |
| Security controls hold | Tested by the authors. No outside review. | [Security tests](docs/security_tests.md) |

[All results](docs/RESULTS.md) · [Readiness checklist](docs/readiness.md) · [Known limits](docs/known_limits.md) · [Evidence index](docs/evidence/INDEX.md)

## Run it for real

1. Give each tenant a key, and set limits: [authentication](docs/authentication.md), [tenant limits](docs/tenant_quotas.md).
2. Start the Gateway and the Console behind TLS: [Compose](monitoring/deploy/README.md) or [Kubernetes](docs/kubernetes.md).
3. Load `monitoring/rules` into Prometheus, run the [synthetic probe](docs/alerts.md#the-synthetic-probe), and point Alertmanager at the [notifier](docs/incident_lifecycle.md).
4. [Make a page reach a phone](docs/paging.md), and set up the alarm for when the monitoring itself dies.

## Develop

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,online,stress,tracing]" aiohttp prometheus_client
python -m pytest -q tests
```

Python 3.10 or later. CI runs the tests with 3.11 on Linux and Windows, checks every alert rule with `promtool`, scans dependencies, images and history, and starts both Compose stacks and a kind cluster. [Supply chain](docs/supply_chain.md) · [Architecture decisions](docs/architecture_decisions.md) · [Rules for contributors](AGENTS.md)

## License

MIT. See [LICENSE](LICENSE). The vendored dashboard under `monitoring/demo/` keeps its own license.
