"""Generate the Fleet Grafana dashboard: hosts, GPU tier, serving SLOs, proactive
alerts, incidents and tenant governance on one page.

    python monitoring/dashboards/build_fleet.py > monitoring/demo/dashboards/fleet.json

The dashboard uses a datasource variable, so the same JSON works in the Compose
demo and on any Prometheus that scrapes node_exporter, the NVML exporter, vLLM,
the gateway and the incident notifier. Panels whose exporter is not scraped show
"No data" rather than a made-up value.
"""
import json
import sys

DS = {"type": "prometheus", "uid": "${datasource}"}
LOKI_DS = {"type": "loki", "uid": "${datasource}"}
FS = 'fstype!~"tmpfs|overlay|squashfs|ramfs|nsfs"'
PREDICTIVE = "HostDiskWillFillIn4h|HostMemoryWillExhaustIn1h|KVCacheWillSaturateIn10m|RequestQueueBuilding"

_next_id = iter(range(1, 1000))


def target(expr, legend="", ref="A", instant=False):
    t = {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend}
    if instant:
        t.update(instant=True, range=False, format="table")
    return t


def panel(title, kind, targets, x, y, w, h, unit=None, description="", **extra):
    defaults = {"unit": unit} if unit else {}
    defaults.update(extra.pop("defaults", {}))
    p = {"id": next(_next_id), "title": title, "type": kind, "datasource": DS, "description": description,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "fieldConfig": {"defaults": defaults, "overrides": []}, "targets": targets}
    p.update(extra)
    return p


def row(title, y):
    return {"id": next(_next_id), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def build():
    panels = []
    y = 0
    panels.append(row("Fleet hosts (node_exporter)", y)); y += 1
    panels += [
        panel("Hosts up", "stat", [target('up{job="node", host=~"$host"}', "{{host}}")], 0, y, 4, 6,
              description="1 = node_exporter scrape succeeded",
              defaults={"mappings": [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                                                     "1": {"text": "UP", "color": "green"}}}]}),
        panel("CPU busy", "timeseries", [target(
            '100 * (1 - avg by (host) (rate(node_cpu_seconds_total{mode="idle", host=~"$host"}[$__rate_interval])))',
            "{{host}}")], 4, y, 5, 6, "percent", defaults={"min": 0, "max": 100}),
        panel("Memory available", "timeseries", [target(
            '100 * node_memory_MemAvailable_bytes{host=~"$host"} / node_memory_MemTotal_bytes{host=~"$host"}',
            "{{host}}")], 9, y, 5, 6, "percent", defaults={"min": 0, "max": 100}),
        panel("Lowest disk free", "timeseries", [target(
            f'min by (host) (100 * node_filesystem_avail_bytes{{{FS}, host=~"$host"}} '
            f'/ node_filesystem_size_bytes{{{FS}, host=~"$host"}})', "{{host}}")], 14, y, 5, 6, "percent",
              defaults={"min": 0, "max": 100}),
        panel("Network", "timeseries", [
            target('sum by (host) (rate(node_network_receive_bytes_total{device!="lo", host=~"$host"}[$__rate_interval]))',
                   "{{host}} rx", "A"),
            target('sum by (host) (rate(node_network_transmit_bytes_total{device!="lo", host=~"$host"}[$__rate_interval]))',
                   "{{host}} tx", "B")], 19, y, 5, 6, "Bps"),
    ]
    y += 6
    panels.append(row("GPU tier (NVML exporter, vLLM)", y)); y += 1
    panels += [
        panel("GPU utilisation", "timeseries", [target("nvml_gpu_utilization_percent", "{{instance}}")],
              0, y, 6, 7, "percent", defaults={"min": 0, "max": 100}),
        panel("GPU memory used", "timeseries", [target("nvml_memory_used_bytes / nvml_memory_total_bytes", "{{instance}}")],
              6, y, 6, 7, "percentunit", defaults={"min": 0, "max": 1}),
        panel("GPU power and temperature", "timeseries", [
            target("nvml_power_watts", "power W", "A"), target("nvml_temperature_celsius", "temp \u00b0C", "B")],
              12, y, 6, 7),
        panel("vLLM KV cache and queue", "timeseries", [
            target("vllm:kv_cache_usage_perc", "KV cache used", "A"),
            target("vllm:num_requests_waiting", "waiting", "B"),
            target("vllm:num_requests_running", "running", "C")], 18, y, 6, 7),
    ]
    y += 7
    panels.append(row("Serving SLOs (gateway)", y)); y += 1
    panels += [
        panel("TTFT p95 by group", "timeseries", [target(
            'histogram_quantile(0.95, sum by (group, le) (rate(gateway_ttft_seconds_bucket{probe="0"}[$__rate_interval])))',
            "{{group}}")], 0, y, 8, 7, "s", defaults={"min": 0}),
        panel("Requests by outcome", "timeseries", [target(
            'sum by (group, status) (rate(gateway_requests_total{probe="0"}[$__rate_interval]))',
            "{{group}} {{status}}")], 8, y, 8, 7, "reqps"),
        panel("In-flight by group", "timeseries", [target("sum by (group) (gateway_inflight)", "{{group}}")],
              16, y, 8, 7),
    ]
    y += 7
    panels.append(row("Proactive alerts and incidents", y)); y += 1
    panels += [
        panel("Firing alerts", "table", [target('ALERTS{alertstate="firing"}', instant=True)], 0, y, 10, 8,
              description="Every alert currently firing, with its labels",
              transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True,
                                                                                 "__name__": True}}}]),
        panel("Predictive alerts (pending or firing)", "timeseries", [target(
            f'sum by (alertname, alertstate) (ALERTS{{alertname=~"{PREDICTIVE}"}})', "{{alertname}} {{alertstate}}")],
              10, y, 8, 8, description="Trend alerts from monitoring/rules/predictive.yml"),
        panel("Open incidents", "stat", [target("incidents_open")], 18, y, 3, 4,
              description="From the incident notifier's /metrics"),
        panel("MTTR p50 (24 h)", "stat", [target(
            "histogram_quantile(0.5, sum by (le) (increase(incident_mttr_seconds_bucket[24h])))")], 21, y, 3, 4, "s"),
        panel("MTTA p50 (24 h)", "stat", [target(
            "histogram_quantile(0.5, sum by (le) (increase(incident_mtta_seconds_bucket[24h])))")], 18, y + 4, 6, 4, "s"),
    ]
    y += 8
    panels.append(row("Tenant governance", y)); y += 1
    panels += [
        panel("Tokens by tenant (24 h)", "bargauge", [target(
            "sum by (group) (increase(gateway_tokens_total[24h]))", "{{group}}", instant=True)], 0, y, 8, 7, "short",
              options={"orientation": "horizontal", "displayMode": "gradient"}),
        panel("Token rate by tenant", "timeseries", [target(
            "sum by (group) (rate(gateway_tokens_total[$__rate_interval]))", "{{group}}")], 8, y, 8, 7, "short"),
        panel("Failed or rejected requests by tenant", "timeseries", [target(
            'sum by (group) (rate(gateway_requests_total{status!="ok"}[$__rate_interval]))', "{{group}}")],
              16, y, 8, 7, "reqps", description="Includes 429 in-flight-cap and quota rejections"),
    ]
    y = 40
    panels.append({"id": next(_next_id), "title": "Fleet logs (Loki)", "type": "text", "datasource": DS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "targets": [{"refId": "A", "datasource": DS, "expr": "vector(0)"}], "options": {"mode": "markdown", "content": "### Fleet logs (Loki)"}}); y += 1
    panels.append({"id": next(_next_id), "title": "Fleet logs (gateway, notifier, mock-backend)", "type": "logs", "datasource": LOKI_DS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 8}, "targets": [{"refId": "A", "datasource": LOKI_DS, "expr": '{service=~"gateway(or)notifier(or)mock-backend"}'}], "options": {"showTime": True, "showLabels": True, "wrapLogMessage": True, "dedupStrategy": "none", "enableLogDetails": True}})
    y += 8
    return {
        "schemaVersion": 41, "title": "Ops | Fleet", "uid": "ops-fleet",
        "description": "Hosts, GPU tier, serving SLOs, proactive alerts, incidents and tenant governance",
        "tags": ["ops", "fleet"], "timezone": "browser", "refresh": "15s",
        "time": {"from": "now-6h", "to": "now"},
        "templating": {"list": [
            {"name": "datasource", "label": "Prometheus", "type": "datasource", "query": "prometheus",
             "current": {}, "hide": 0},
            {"name": "host", "label": "Host", "type": "query", "datasource": DS,
             "query": {"query": 'label_values(up{job="node"}, host)', "refId": "host"},
             "definition": 'label_values(up{job="node"}, host)', "includeAll": True, "multi": True,
             "allValue": ".*", "current": {"text": "All", "value": "$__all"}, "refresh": 2, "hide": 0},
        ]},
        "panels": panels,
    }


if __name__ == "__main__":
    json.dump(build(), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
