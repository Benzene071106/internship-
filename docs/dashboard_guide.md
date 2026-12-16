# Reading the Fleet dashboard

For the shared DGX, import **Ops | Fleet (DGX host and GPU)** and select the Prometheus data source that receives the DGX remote write. This view shows host and NVML data, with a short status strip for those exporters. Serving, incident, tenant and log panels belong to the full Compose Fleet view. [DGX dashboard JSON](../monitoring/dgx/dashboards/fleet.json) ? [Telemetry record](evidence/real_telemetry.md)

## Full Fleet view

Start with the status strip for current problems, then open the row for the affected signal. Check the time range and the panel's source before interpreting it. [Compose Fleet JSON](../monitoring/demo/dashboards/fleet.json) ? [Demo setup](../monitoring/demo/README.md)

| Row | What to read |
|---|---|
| Status strip | Check for hosts down, paging alerts and open incidents. Worst TTFT versus SLO shows the highest ratio across groups. Use the Serving SLOs row to find the group. Read request rate alongside server errors and policy rejections to distinguish an outage from admission limits. |
| Hosts | Compare CPU busy, available memory, lowest disk free and network activity across hosts. Check whether resource pressure and the serving symptom start together. |
| GPU tier | Check exporter connectivity first, then GPU utilisation and memory use. If vLLM metrics are connected, use KV-cache occupancy and the running and waiting queue series to investigate serving pressure. |
| Serving SLOs | Compare each group's tail time to first token (TTFT) against its SLO. Use requests and in-flight work by group to see where latency and demand moved together. |
| Alerts and incidents | Read firing alerts by severity and group. The predictive timeline shows pending and firing states. MTTA measures time to acknowledge and MTTR measures time to resolve recorded incidents. |
| Tenant governance | Use token totals and token rate to see usage per tenant. Rejections show which tenants hit admission limits. Read them alongside serving and server-error panels. |
| Logs | Correlate gateway, notifier and mock-backend events by service and time. Logs depend on the Loki pipeline and separate service log shipping. |

**Colours.** Grey means unavailable data, no observed traffic, or a disconnected source. Read the tile label for the distinction. Amber signals a warning threshold or a pending predictive alert. Red marks a critical threshold, a firing predictive alert or a down component, depending on the panel. The status strip labels healthy host and page counts as **All up** and **None firing**.

**Dashed lines.** On resource panels they are trend projections computed from recent samples. On the serving TTFT chart they are the configured SLOs. Compare projections with the live series before acting.

**Shared DGX.** The read-only DGX Prometheus setup scrapes the host and NVML exporters. The full Fleet view's **vLLM KV cache** and **vLLM queue** panels require a vLLM scrape. The DGX view omits them along with the gateway, notifier and Loki panels because those sources are outside the read-only configuration. [DGX telemetry record](evidence/real_telemetry.md)
