"""Generate the Fleet Grafana dashboard.

    python monitoring/dashboards/build_fleet.py > monitoring/demo/dashboards/fleet.json

Layout: a status strip that answers "is anything wrong right now?", then hosts,
GPU tier, serving SLOs, alerts and incidents, and tenant governance.

Design rules:
- Colour means state: green ok, amber warning, red act now. Grey means "not
  connected" — a missing exporter is never shown as healthy.
- SLO targets come from configs/slos.yaml, not from numbers typed here.
- A panel with no exporter says which exporter is missing instead of "No data".
"""
import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DS = {"type": "prometheus", "uid": "${datasource}"}
LOKI_DS = {"type": "loki", "uid": "${loki}"}
FS = 'fstype!~"tmpfs|overlay|squashfs|ramfs|nsfs"'
PREDICTIVE = "HostDiskWillFillIn4h|HostMemoryWillExhaustIn1h|KVCacheWillSaturateIn10m|RequestQueueBuilding"
GREEN, AMBER, RED, BLUE, GREY = "green", "#FF9830", "red", "#5794F2", "#8E8E8E"
NOT_CONNECTED = -1  # sentinel returned by queries when an exporter is absent

_ids = iter(range(1, 1000))


def slo_targets():
    data = yaml.safe_load((ROOT / "configs" / "slos.yaml").read_text(encoding="utf-8"))
    return {group: float(cfg["ttft_p95_s"]) for group, cfg in data["targets"].items()}


def t(expr, legend="", ref="A", table=False):
    target = {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend}
    if table:
        target.update(instant=True, range=False, format="table")
    return target


def steps(*pairs):
    """steps((base_colour, None), (colour, threshold), ...)"""
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in pairs]}


NO_TRAFFIC = -2


def no_traffic(expr):
    """expr, or a grey 'No gateway traffic' when the gateway has never reported a request."""
    return (f"(({expr}) and on() (count(gateway_requests_total) > 0)) "
            f"or (absent(gateway_requests_total) * {NO_TRAFFIC})")


NO_TRAFFIC_MAPPING = [{"type": "value", "options": {str(NO_TRAFFIC): {"text": "No gateway traffic", "color": GREY}}}]


def not_connected_mapping(what):
    return [{"type": "value", "options": {str(NOT_CONNECTED): {"text": f"{what} not connected", "color": GREY}}}]


def or_not_connected(expr, presence):
    """Return expr, or the sentinel when the presence metric does not exist at all."""
    return f"({expr}) or (absent({presence}) * {NOT_CONNECTED})"


def panel(title, kind, targets, x, y, w, h, *, unit=None, description="", thresholds=None, no_value=None,
          mappings=None, color=None, custom=None, options=None, overrides=None, transformations=None,
          decimals=None, minimum=None, maximum=None):
    defaults = {}
    for key, value in (("unit", unit), ("thresholds", thresholds), ("noValue", no_value), ("mappings", mappings),
                       ("color", color), ("custom", custom), ("decimals", decimals), ("min", minimum),
                       ("max", maximum)):
        if value is not None:
            defaults[key] = value
    p = {"id": next(_ids), "title": title, "type": kind, "datasource": DS, "description": description,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "fieldConfig": {"defaults": defaults, "overrides": overrides or []}, "targets": targets}
    if options:
        p["options"] = options
    if transformations:
        p["transformations"] = transformations
    return p


def stat(title, expr, x, y, w, *, unit=None, thresholds=None, mappings=None, no_value="—", description="",
         decimals=None, color_mode="background"):
    target = t(expr)
    target.update(instant=True, range=False)
    return panel(title, "stat", [target], x, y, w, 4, unit=unit, description=description, decimals=decimals,
                 thresholds=thresholds or steps((BLUE, None)), mappings=mappings, no_value=no_value,
                 color={"mode": "thresholds"},
                 options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                          "colorMode": color_mode, "graphMode": "none", "justifyMode": "center",
                          "textMode": "value", "orientation": "auto", "wideLayout": True})


def series(title, targets, x, y, w, h, *, unit=None, thresholds=None, threshold_style="off", no_value=None,
           description="", minimum=None, maximum=None, overrides=None, stack=False, fill=10):
    custom = {"lineWidth": 2, "fillOpacity": fill, "showPoints": "never", "spanNulls": True,
              "thresholdsStyle": {"mode": threshold_style}}
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
    return panel(title, "timeseries", targets, x, y, w, h, unit=unit, description=description,
                 thresholds=thresholds, no_value=no_value, minimum=minimum, maximum=maximum,
                 color={"mode": "palette-classic"}, custom=custom, overrides=overrides,
                 options={"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                          "tooltip": {"mode": "multi", "sort": "desc"}})


PROJECTION = [{"matcher": {"id": "byRegexp", "options": ".*projected.*"},
               "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [4, 6]}},
                              {"id": "custom.fillOpacity", "value": 0},
                              {"id": "custom.lineWidth", "value": 1}]}]


def row(title, y):
    return {"id": next(_ids), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def ttft_p95(selector, window="5m"):
    return (f'histogram_quantile(0.95, sum by (group, le) '
            f'(rate(gateway_ttft_seconds_bucket{{probe="0"{selector}}}[{window}])))')


def build(*, dgx=False):
    node_job = 'job="node", ' if dgx else ""
    node_host = f'{{{node_job}host=~"$host"}}'
    node_disk = f'{{{node_job}{FS}, host=~"$host"}}'
    nvml_job = '{job="nvml"}' if dgx else ""
    slos = slo_targets()
    by_target = {}
    for group, target in slos.items():
        by_target.setdefault(target, []).append(group)
    worst_ratio = "max(" + " or ".join(
        ttft_p95(",group=~" + json.dumps("|".join(groups))) + f" / {target:g}"
        for target, groups in sorted(by_target.items())) + ")"
    requests = 'sum(rate(gateway_requests_total{probe="0"}[5m]))'
    server_errors = '(sum(rate(gateway_server_errors_total{probe="0"}[5m])) or vector(0))'
    not_ok = '(sum(rate(gateway_requests_total{probe="0",status!="ok"}[5m])) or vector(0))'

    panels, y = [], 0
    # ---------------------------------------------------------------- status strip
    panels += [
        stat("Hosts down", 'count(up{job="node"}) - sum(up{job="node"})', 0, y, 3,
             thresholds=steps((GREEN, None), (RED, 1)), no_value="No hosts scraped",
             mappings=[{"type": "value", "options": {"0": {"text": "All up", "color": GREEN}}}],
             description="node_exporter targets not answering"),
        stat("Paging alerts", 'count(ALERTS{alertstate="firing",severity="page"}) or vector(0)', 3, y, 3,
             thresholds=steps((GREEN, None), (RED, 1)),
             mappings=[{"type": "value", "options": {"0": {"text": "None firing", "color": GREEN}}}],
             description="Alerts with severity=page firing now"),
        stat("Open incidents", or_not_connected("incidents_open", "incidents_open"), 6, y, 3,
             thresholds=steps((GREY, None), (GREEN, 0), (AMBER, 1), (RED, 3)),
             mappings=not_connected_mapping("Notifier"), description="From the incident notifier"),
        stat("Worst TTFT p95 vs SLO", no_traffic(worst_ratio), 9, y, 4, unit="percentunit", decimals=0,
             thresholds=steps((GREY, None), (GREEN, 0), (AMBER, 0.8), (RED, 1)), no_value="No traffic",
             mappings=NO_TRAFFIC_MAPPING,
             description="Highest group TTFT p95 (5 min) as a share of its SLO in configs/slos.yaml; 100% = at SLO"),
        stat("Request rate", no_traffic(requests), 13, y, 3, unit="reqps", no_value="No traffic",
             thresholds=steps((GREY, None), (BLUE, 0)), mappings=NO_TRAFFIC_MAPPING,
             description="Production requests through the gateway (5 min)"),
        stat("5xx errors", no_traffic(f"{server_errors} / {requests}"), 16, y, 4, unit="percentunit", decimals=1,
             thresholds=steps((GREY, None), (GREEN, 0), (AMBER, 0.01), (RED, 0.05)), no_value="No traffic",
             mappings=NO_TRAFFIC_MAPPING,
             description="Share of requests failing with HTTP 5xx (5 min); GatewayServerErrors pages above 5%"),
        stat("Rejected by policy", no_traffic(f"{not_ok} - {server_errors}"), 20, y, 4, unit="reqps", decimals=2,
             thresholds=steps((GREY, None), (BLUE, 0)), mappings=NO_TRAFFIC_MAPPING,
             description="429 cap/quota rejections and client errors (5 min): governance working, not an outage"),
    ]
    y += 4
    # ---------------------------------------------------------------- hosts
    panels.append(row("Hosts", y)); y += 1
    panels += [
        series("CPU busy", [t(f'100 * (1 - avg by (host) (rate(node_cpu_seconds_total{{{node_job}mode="idle", host=~"$host"}}'
                              '[$__rate_interval])))', "{{host}}")], 0, y, 6, 7, unit="percent", minimum=0,
               maximum=100, thresholds=steps((GREEN, None), (AMBER, 70), (RED, 90)), threshold_style="dashed",
               no_value="No node_exporter"),
        series("Memory available (dashed: projected 1 h)", [
            t(f'100 * node_memory_MemAvailable_bytes{node_host} / node_memory_MemTotal_bytes{node_host}',
              "{{host}}", "A"),
            t(f'clamp(100 * predict_linear(node_memory_MemAvailable_bytes{node_host}[30m], 3600) '
              f'/ node_memory_MemTotal_bytes{node_host}, 0, 100)', "{{host}} projected +1 h", "B")], 6, y, 6, 7,
               overrides=PROJECTION,
               unit="percent", minimum=0, maximum=100, thresholds=steps((RED, None), (AMBER, 20), (GREEN, 30)),
               threshold_style="dashed", no_value="No node_exporter"),
        series("Lowest disk free (dashed: projected 4 h)", [
            t(f'min by (host) (100 * node_filesystem_avail_bytes{node_disk} '
              f'/ node_filesystem_size_bytes{node_disk})', "{{host}}", "A"),
            t(f'clamp(min by (host) (100 * predict_linear(node_filesystem_avail_bytes{node_disk}[1h], '
              f'4 * 3600) / node_filesystem_size_bytes{node_disk}), 0, 100)', "{{host}} projected +4 h", "B")],
               12, y, 6, 7, overrides=PROJECTION, unit="percent", minimum=0, maximum=100,
               thresholds=steps((RED, None), (AMBER, 15), (GREEN, 25)), threshold_style="dashed",
               no_value="No node_exporter"),
        series("Network", [
            t(f'sum by (host) (rate(node_network_receive_bytes_total{{{node_job}device!="lo", host=~"$host"}}[$__rate_interval]))',
              "{{host}} in", "A"),
            t(f'-sum by (host) (rate(node_network_transmit_bytes_total{{{node_job}device!="lo", host=~"$host"}}[$__rate_interval]))',
              "{{host}} out", "B")], 18, y, 6, 7, unit="Bps", no_value="No node_exporter",
               description="Receive above the axis, transmit below"),
    ]
    y += 7
    # ---------------------------------------------------------------- GPU tier
    panels.append(row("GPU tier", y)); y += 1
    no_gpu = "No GPU exporter in this environment"
    panels += [
        stat("GPU telemetry", or_not_connected('count(up{job="nvml"} == 1)', 'up{job="nvml"}'), 0, y, 4,
             thresholds=steps((GREY, None), (RED, 0), (GREEN, 1)),
             mappings=not_connected_mapping("NVML exporter") + [
                 {"type": "value", "options": {"0": {"text": "Exporter down", "color": RED}}},
                 {"type": "range", "options": {"from": 1, "to": 1e9, "result": {"text": "Connected",
                                                                                 "color": GREEN}}}]),
        series("GPU utilisation", [t(f"nvml_gpu_utilization_percent{nvml_job}", "{{host}}")], 4, y, 5, 6, unit="percent",
               minimum=0, maximum=100, no_value=no_gpu),
        series("GPU memory used (dashed: projected 30 min)", [
            t(f"nvml_memory_used_bytes{nvml_job} / nvml_memory_total_bytes{nvml_job}", "{{host}}", "A"),
            t(f"clamp(predict_linear(nvml_memory_used_bytes{nvml_job}[15m], 1800) / nvml_memory_total_bytes{nvml_job}, 0, 1)",
              "{{host}} projected +30 min", "B")], 9, y, 5, 6, overrides=PROJECTION, unit="percentunit", minimum=0, maximum=1, no_value=no_gpu,
               thresholds=steps((GREEN, None), (AMBER, 0.85), (RED, 0.95)), threshold_style="dashed"),
        series("vLLM KV cache (dashed: projected 10 min)", [
            t("vllm:kv_cache_usage_perc", "KV cache used", "A"),
            t("clamp(predict_linear(vllm:kv_cache_usage_perc[5m], 600), 0, 1)", "projected +10 min", "B")],
               14, y, 5, 6, overrides=PROJECTION,
               unit="percentunit", minimum=0, maximum=1, no_value="No vLLM scrape on this GPU (see docs/evidence/real_telemetry.md)",
               thresholds=steps((GREEN, None), (AMBER, 0.8), (RED, 0.95)), threshold_style="dashed",
               description="Needs a vLLM /metrics scrape. The shared DGX Prometheus scrapes only host and NVML exporters."),
        series("vLLM queue", [t("vllm:num_requests_waiting", "waiting", "A"),
                              t("vllm:num_requests_running", "running", "B")], 19, y, 5, 6, no_value="No vLLM scrape on this GPU (see docs/evidence/real_telemetry.md)",
               description="Needs a vLLM /metrics scrape. The shared DGX Prometheus scrapes only host and NVML exporters."),
    ]
    panels[-5]["gridPos"]["h"] = 6
    y += 6
    # ---------------------------------------------------------------- serving SLOs
    panels.append(row("Serving SLOs", y)); y += 1
    slo_lines = [t(f"vector({target:g})", f"SLO {target:g} s ({', '.join(groups)})", chr(ord("B") + i))
                 for i, (target, groups) in enumerate(sorted(by_target.items()))]
    slo_overrides = [{"matcher": {"id": "byRegexp", "options": "^SLO .*"},
                      "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                                     {"id": "color", "value": {"mode": "fixed", "fixedColor": RED}},
                                     {"id": "custom.fillOpacity", "value": 0},
                                     {"id": "custom.lineWidth", "value": 1}]}]
    panels += [
        series("TTFT p95 by group (dashed: SLO)", [{**t(ttft_p95("", "$__rate_interval"), "{{group}}"), "exemplar": True}] + slo_lines,
               0, y, 10, 8, unit="s", minimum=0, overrides=slo_overrides, no_value="No traffic", fill=0,
               description="Gateway time to first token, p95. Dashed red lines are the targets in configs/slos.yaml"),
        series("Request rate by group", [t('sum by (group) (rate(gateway_requests_total{probe="0",status="ok"}'
                                           '[$__rate_interval]))', "{{group}}")], 10, y, 7, 8, unit="reqps",
               stack=True, fill=30, no_value="No traffic", description="Successful production requests, stacked"),
        series("In flight by group", [t("sum by (group) (gateway_inflight)", "{{group}}")], 17, y, 7, 8,
               stack=True, fill=30, no_value="No traffic"),
    ]
    y += 8
    panels += [
        series(f"Error budget left: {title}", [t(f'gateway:error_budget_left:ratio{{slo="{slo}"}}', "{{group}}")],
               x, y, 12, 7, unit="percentunit", minimum=-1, maximum=1, no_value="No traffic", fill=0,
               thresholds=steps((RED, None), (AMBER, 0), (GREEN, 0.25)), threshold_style="dashed",
               description=f"{what} 100% means that nothing was used, 0% that the target is just met, below 0% that it "
                           "is missed. Over the last 7 days, or 84 minutes in the demo")
        for x, slo, title, what in (
            (0, "availability", "requests served", "Target: 99.5% of requests end without a 5xx."),
            (12, "ttft", "first token", "Target: 95% of requests meet the time in configs/slos.yaml."))
    ]
    y += 7
    # ---------------------------------------------------------------- alerts and incidents
    panels.append(row("Alerts and incidents", y)); y += 1
    severity_colours = {"type": "value", "options": {
        "page": {"color": RED, "index": 0}, "ticket": {"color": AMBER, "index": 1}, "info": {"color": BLUE, "index": 2}}}
    panels += [
        panel("Firing alerts", "table",
              [t('max by (alertname, severity, group) (ALERTS{alertstate="firing", alertname!="Watchdog", '
                 'severity!="info"})', table=True)], 0, y, 9, 9,
              description="Firing page and ticket alerts, one row per alert, severity and group. "
                          "Runbooks are linked from each alert's notification.",
              no_value="Nothing firing",
              custom={"align": "left", "cellOptions": {"type": "auto"}},
              transformations=[{"id": "organize", "options": {
                  "excludeByName": {"Time": True, "Value": True},
                  "indexByName": {"severity": 0, "alertname": 1, "group": 2},
                  "renameByName": {"alertname": "Alert", "severity": "Severity", "group": "Group"}}}],
              overrides=[{"matcher": {"id": "byName", "options": "Severity"},
                          "properties": [{"id": "custom.cellOptions", "value": {"type": "color-background"}},
                                         {"id": "mappings", "value": [severity_colours]},
                                         {"id": "custom.width", "value": 90}]},
                         {"matcher": {"id": "byName", "options": "Alert"},
                          "properties": [{"id": "custom.width", "value": 190}]}],
              options={"showHeader": True, "cellHeight": "sm"}),
        panel("Predictive alerts", "state-timeline",
              [t(f'max by (alertname) (ALERTS{{alertname=~"{PREDICTIVE}",alertstate="firing"}} * 2) or '
                 f'max by (alertname) (ALERTS{{alertname=~"{PREDICTIVE}",alertstate="pending"}})', "{{alertname}}")], 9, y, 9, 9,
              description="Trend alerts from monitoring/rules/predictive.yml: amber = pending, red = firing",
              no_value="No resource is trending towards exhaustion",
              thresholds=steps((GREEN, None), (AMBER, 1), (RED, 2)), color={"mode": "thresholds"},
              mappings=[{"type": "value", "options": {"1": {"text": "pending"}, "2": {"text": "firing"}}}],
              options={"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                       "legend": {"showLegend": False}}),
        stat("MTTA p50 (24 h)", or_not_connected(
            "histogram_quantile(0.5, sum by (le) (increase(incident_mtta_seconds_bucket[24h])))",
            "incident_mtta_seconds_bucket"), 18, y, 6, unit="s", no_value="No acknowledged incidents yet",
             thresholds=steps((GREY, None), (GREEN, 0), (AMBER, 300), (RED, 900)),
             mappings=not_connected_mapping("Notifier"), description="Median time from opening to acknowledgement"),
        stat("MTTR p50 (24 h)", or_not_connected(
            "histogram_quantile(0.5, sum by (le) (increase(incident_mttr_seconds_bucket[24h])))",
            "incident_mttr_seconds_bucket"), 18, y + 4, 6, unit="s", no_value="No resolved incidents yet",
             thresholds=steps((GREY, None), (GREEN, 0), (AMBER, 1800), (RED, 3600)),
             mappings=not_connected_mapping("Notifier"), description="Median time from opening to resolution"),
    ]
    panels[-1]["gridPos"]["h"] = 5
    y += 9
    # ---------------------------------------------------------------- governance
    panels.append(row("Tenant governance", y)); y += 1
    panels += [
        panel("Tokens by tenant (selected range)", "barchart",
              [t('sort_desc(sum by (group) (increase(gateway_tokens_total[$__range])))', table=True)],
              0, y, 8, 8, unit="short", no_value="No traffic", color={"mode": "fixed", "fixedColor": BLUE},
              transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True},
                                                               "renameByName": {"Value": "tokens"}}}],
              options={"orientation": "horizontal", "xField": "group", "showValue": "always",
                       "legend": {"showLegend": False}, "barWidth": 0.7, "groupWidth": 0.7}),
        series("Token rate by tenant", [t("sum by (group) (rate(gateway_tokens_total[$__rate_interval]))",
                                          "{{group}}")], 8, y, 8, 8, unit="short", stack=True, fill=30,
               no_value="No traffic", description="Prompt + output tokens per second"),
        series("Server errors and policy rejections by tenant", [
            t('sum by (group) (rate(gateway_server_errors_total{probe="0"}[$__rate_interval]))', "{{group}} 5xx", "A"),
            t('sum by (group) (rate(gateway_requests_total{probe="0",status!="ok"}[$__rate_interval])) - '
              '(sum by (group) (rate(gateway_server_errors_total{probe="0"}[$__rate_interval])) or '
              'sum by (group) (rate(gateway_requests_total{probe="0",status!="ok"}[$__rate_interval])) * 0)',
              "{{group}} rejected", "B")], 16, y, 8, 8, unit="reqps",
               no_value="No failed or rejected requests",
               description="5xx = outage signal. Rejected = 429 caps/quotas and client errors (policy working)",
               overrides=[{"matcher": {"id": "byRegexp", "options": ".* 5xx$"},
                           "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": RED}}]}]),
    ]
    y += 8
    panels.append(row("Logs", y)); y += 1
    panels.append({"id": next(_ids), "title": "Fleet logs (gateway, notifier, mock-backend)", "type": "logs", "datasource": LOKI_DS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 8}, "targets": [{"refId": "A", "datasource": LOKI_DS, "expr": '{service=~"gateway|notifier|mock-backend"}'}], "options": {"showTime": True, "showLabels": True, "wrapLogMessage": True, "dedupStrategy": "none", "enableLogDetails": True}})
    y += 8
    return {
        "schemaVersion": 41, "title": "Ops | Fleet", "uid": "ops-fleet",
        "description": ("Is anything wrong right now? Hosts, GPU tier, serving SLOs, alerts, incidents and tenants. "
                        "Grey = exporter not connected, never healthy. Dashed = projection. Host and GPU rows show "
                        "MEASURED telemetry on the DGX; the Docker demo drives them with SYNTHETIC mock traffic. "
                        "Serving rows need a vLLM scrape."),
        "tags": ["ops", "fleet"], "timezone": "browser", "refresh": "15s", "graphTooltip": 1,
        "time": {"from": "now-24h", "to": "now"},
        "links": [{"title": "Evidence index", "type": "link", "targetBlank": True,
                   "url": "https://github.com/Benzene071106/internship-/blob/main/docs/evidence/INDEX.md"}],
        "annotations": {"list": [
            {"name": "Restarts and configuration changes", "datasource": DS, "enable": True, "iconColor": "blue",
             "expr": 'ALERTS{kind="change",alertstate="firing"}', "step": "60s",
             "titleFormat": "{{alertname}}", "textFormat": "{{job}} {{instance}}"}]},
        "templating": {"list": [
            {"name": "datasource", "label": "Prometheus", "type": "datasource", "query": "prometheus",
             "current": {}, "hide": 0},
            {"name": "loki", "label": "Loki", "type": "datasource", "query": "loki", "current": {}, "hide": 0},
            {"name": "host", "label": "Host", "type": "query", "datasource": DS,
             "query": {"query": 'label_values(up{job="node"}, host)', "refId": "host"},
             "definition": 'label_values(up{job="node"}, host)', "includeAll": True, "multi": True,
             "allValue": ".*", "current": {"text": "All", "value": "$__all"}, "refresh": 2, "hide": 0},
        ]},
        "panels": panels,
    }


def build_dgx():
    dashboard = build(dgx=True)
    panels = {panel["title"]: panel for panel in dashboard["panels"]}
    hosts = panels["Hosts down"]
    hosts["gridPos"]["w"] = 12
    gpu = stat("GPU telemetry", 'min(up{job="nvml"})', 12, 0, 12,
               thresholds=steps((RED, None), (GREEN, 1)), no_value="No NVML samples",
               mappings=[{"type": "value", "options": {
                   "0": {"text": "Exporter down", "color": RED},
                   "1": {"text": "Connected", "color": GREEN},
               }}])
    utilisation = "GPU utilisation"
    memory = "GPU memory used (dashed: projected 30 min)"
    panels[utilisation]["gridPos"].update(x=0, w=12)
    panels[memory]["gridPos"].update(x=12, w=12)
    dashboard.update(
        title="Ops | Fleet (DGX host and GPU)",
        uid="ops-fleet-dgx",
        description=("Read-only DGX host and NVML telemetry. Dashed resource trends are projections. "
                     "Use the Compose Fleet dashboard for serving, incidents, governance and logs."),
        panels=[hosts, gpu, *(panels[name] for name in (
            "Hosts", "CPU busy", "Memory available (dashed: projected 1 h)",
            "Lowest disk free (dashed: projected 4 h)", "Network", "GPU tier", utilisation, memory,
        ))],
    )
    dashboard["templating"]["list"] = [var for var in dashboard["templating"]["list"] if var["name"] != "loki"]
    return dashboard


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dgx", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    json.dump(build_dgx() if args.dgx else build(), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
