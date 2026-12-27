"""Generate the Grafana Cloud fleet dashboard for the DGX: four pillars, live data only.

    python monitoring/dashboards/build_cloud.py [ALERT_FOLDER_UID] > monitoring/dgx/dashboards/fleet_cloud.json

Queries use the node (job="node"), NVML (job="nvml") and vLLM (job="vllm") scrape jobs. The vLLM panels
fill only while a server is running on the DGX and the DGX Prometheus scrapes it (monitoring/dgx/prom.example.yml).
Gateway and notifier panels live in the Docker demo dashboard (build_fleet.py). Alert rules come from
monitoring/dgx/cloud_rules.py.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fleet as f  # noqa: E402

N = 'job="node"'
G = 'job="nvml"'
V = 'job="vllm"'
IDLE = "No server running right now: panels fill while a measured run serves"
FS = f.FS
GATE_MIB = 2048
GATE = (f'(nvml_memory_used_bytes{{{G}}} <= bool {GATE_MIB} * 1024 * 1024)'
        f' * (nvml_gpu_utilization_percent{{{G}}} < bool 30)')
WEEK = 7 * 86400
LONG = [{"type": "range", "options": {"from": WEEK, "to": None, "result": {"text": "> 7 days", "color": f.GREEN}}}]
TTF = f.steps((f.RED, None), (f.AMBER, 3600), (f.GREEN, 4 * 3600))


def ttf(expr_avail, expr_rate):
    """Seconds until a resource runs out at its current trend, capped at a week."""
    return f"min(clamp_max(({expr_avail}) / clamp_min({expr_rate}, 1e-9), {WEEK}))"


def text(title, md, x, y, w, h):
    return {"id": next(f._ids), "type": "text", "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"mode": "markdown", "content": md}}


def build(folder_uid=""):
    p, y = [], 0
    up_map = [{"type": "value", "options": {"0": {"text": "Down", "color": f.RED},
                                             "1": {"text": "Up", "color": f.GREEN}}}]
    p += [
        f.stat("DGX host", f'min(up{{{N}}})', 0, y, 4, thresholds=f.steps((f.RED, None), (f.GREEN, 1)),
               mappings=up_map, description="node_exporter on the DGX answers Prometheus"),
        f.stat("GPU telemetry", f'min(up{{{G}}})', 4, y, 4, thresholds=f.steps((f.RED, None), (f.GREEN, 1)),
               mappings=[{"type": "value", "options": {"0": {"text": "Exporter down", "color": f.RED},
                                                       "1": {"text": "Connected", "color": f.GREEN}}}]),
        f.stat("GPU utilisation now", f'max(nvml_gpu_utilization_percent{{{G}}})', 8, y, 4, unit="percent",
               decimals=0, thresholds=f.steps((f.GREEN, None), (f.AMBER, 30), (f.RED, 90))),
        f.stat("GPU memory in use", f'max(nvml_memory_used_bytes{{{G}}} / nvml_memory_total_bytes{{{G}}})',
               12, y, 4, unit="percentunit", decimals=0, thresholds=f.steps((f.GREEN, None), (f.AMBER, 0.85), (f.RED, 0.95))),
        f.stat("Measured-run gate", f"max({GATE})", 16, y, 4,
               thresholds=f.steps((f.AMBER, None), (f.GREEN, 1)),
               mappings=[{"type": "value", "options": {"0": {"text": "Closed: GPU busy", "color": f.AMBER},
                                                       "1": {"text": "Open: GPU free", "color": f.GREEN}}}],
               description=f"Open when GPU memory <= {GATE_MIB} MiB and utilisation < 30%, the gate in scripts/dgx_fairness.sh"),
        f.stat("Host CPU busy", f'100 * (1 - avg(rate(node_cpu_seconds_total{{{N}, mode="idle"}}[5m])))', 20, y, 4,
               unit="percent", decimals=0, thresholds=f.steps((f.GREEN, None), (f.AMBER, 70), (f.RED, 90))),
    ]
    y += 4

    # ------------------------------------------------------------ 1. unified observability
    p.append(f.row("1 · Unified observability: host, GPU and serving, live", y)); y += 1
    p += [
        f.series("CPU busy", [f.t(f'100 * (1 - avg by (host) (rate(node_cpu_seconds_total{{{N}, mode="idle"}}[$__rate_interval])))', "{{host}}")],
                 0, y, 6, 8, unit="percent", minimum=0, maximum=100),
        f.series("Memory available", [f.t(f'100 * node_memory_MemAvailable_bytes{{{N}}} / node_memory_MemTotal_bytes{{{N}}}', "{{host}}")],
                 6, y, 6, 8, unit="percent", minimum=0, maximum=100),
        f.series("Lowest disk free", [f.t(f'min by (host) (100 * node_filesystem_avail_bytes{{{N}, {FS}}} / node_filesystem_size_bytes{{{N}, {FS}}})', "{{host}}")],
                 12, y, 6, 8, unit="percent", minimum=0, maximum=100),
        f.series("Network (in up, out down)", [
            f.t(f'sum by (host) (rate(node_network_receive_bytes_total{{{N}, device!="lo"}}[$__rate_interval]))', "{{host}} in", "A"),
            f.t(f'-sum by (host) (rate(node_network_transmit_bytes_total{{{N}, device!="lo"}}[$__rate_interval]))', "{{host}} out", "B")],
                 18, y, 6, 8, unit="Bps"),
    ]
    y += 8
    p += [
        f.series("GPU utilisation", [f.t(f'nvml_gpu_utilization_percent{{{G}}}', "B200")], 0, y, 6, 8,
                 unit="percent", minimum=0, maximum=100),
        f.series("GPU memory used", [f.t(f'nvml_memory_used_bytes{{{G}}}', "B200")], 6, y, 6, 8, unit="bytes", minimum=0),
        f.series("GPU power", [f.t(f'nvml_power_watts{{{G}}}', "B200")], 12, y, 6, 8, unit="watt", minimum=0),
        f.series("GPU temperature and SM clock", [
            f.t(f'nvml_temperature_celsius{{{G}}}', "temperature °C", "A"),
            f.t(f'nvml_sm_clock_mhz{{{G}}} / 100', "SM clock (×100 MHz)", "B")], 18, y, 6, 8, minimum=0),
    ]
    y += 8
    p += [
        f.series("vLLM requests running and waiting", [
            f.t(f'sum(vllm:num_requests_running{{{V}}})', "running", "A"),
            f.t(f'sum(vllm:num_requests_waiting{{{V}}})', "waiting", "B")], 0, y, 6, 8, minimum=0, no_value=IDLE,
                 description="Live from the vLLM /metrics endpoint. Alert: VLLMQueueBuilding"),
        f.series("vLLM KV cache used (dashed: projected 10 min)", [
            f.t(f'max(vllm:kv_cache_usage_perc{{{V}}})', "KV cache used", "A"),
            f.t(f'clamp(max(predict_linear(vllm:kv_cache_usage_perc{{{V}}}[5m], 600)), 0, 1)', "projected +10 min", "B")],
                 6, y, 6, 8, unit="percentunit", minimum=0, maximum=1, overrides=f.PROJECTION, no_value=IDLE,
                 thresholds=f.steps((f.GREEN, None), (f.AMBER, 0.6), (f.RED, 0.9)), threshold_style="dashed",
                 description="Alert: VLLMKVCacheWillSaturate"),
        f.series("Time to first token p95", [
            f.t(f'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{{{V}}}[$__rate_interval])))', "p95", "A")],
                 12, y, 6, 8, unit="s", minimum=0, no_value=IDLE,
                 thresholds=f.steps((f.GREEN, None), (f.AMBER, 3), (f.RED, 5)), threshold_style="dashed",
                 description="Server-side TTFT from the vLLM histogram. Group SLOs are 3 s and 5 s. Alert: VLLMTTFTp95High"),
        f.series("Requests finished per second", [
            f.t(f'sum(rate(vllm:request_success_total{{{V}}}[$__rate_interval]))', "finished", "A")],
                 18, y, 6, 8, unit="reqps", minimum=0, no_value=IDLE),
    ]
    y += 8

    # ------------------------------------------------------------ 2. proactive operations
    p.append(f.row("2 · Proactive operations: time left at the current trend", y)); y += 1
    disk_avail = f'node_filesystem_avail_bytes{{{N}, {FS}}}'
    mem_avail = f'node_memory_MemAvailable_bytes{{{N}}}'
    gpu_free = f'nvml_memory_total_bytes{{{G}}} - nvml_memory_used_bytes{{{G}}}'
    p += [
        f.stat("Disk full in", ttf(disk_avail, f"-deriv({disk_avail}[1h])"), 0, y, 6, unit="s",
               thresholds=TTF, mappings=LONG, color_mode="background",
               description="Fastest-filling filesystem, from its 1 h trend; capped at 7 days. Alert: HostDiskWillFillIn4h"),
        f.stat("Host memory runs out in", ttf(mem_avail, f"-deriv({mem_avail}[30m])"), 6, y, 6, unit="s",
               thresholds=TTF, mappings=LONG,
               description="From the 30 min trend; capped at 7 days. Alert: HostMemoryWillExhaustIn1h"),
        f.stat("GPU memory full in", ttf(gpu_free, f'deriv(nvml_memory_used_bytes{{{G}}}[15m])'), 12, y, 6, unit="s",
               thresholds=f.steps((f.RED, None), (f.AMBER, 1800), (f.GREEN, 4 * 3600)), mappings=LONG,
               description="From the 15 min trend; capped at 7 days. Alert: GPUMemoryWillFillIn30m"),
        f.stat("GPU clock throttling", f'sum(nvml_clocks_event_reason{{{G}, reason=~"sw_thermal_slowdown|hw_thermal_slowdown|hw_slowdown|hw_power_brake_slowdown"}})',
               18, y, 6, thresholds=f.steps((f.GREEN, None), (f.RED, 1)),
               mappings=[{"type": "value", "options": {"0": {"text": "None", "color": f.GREEN}}}],
               description="Thermal or power slowdown reasons reported by NVML. Alert: GPUClockThrottled"),
    ]
    y += 4
    p += [
        f.series("Memory available (dashed: projected 1 h)", [
            f.t(f'100 * {mem_avail} / node_memory_MemTotal_bytes{{{N}}}', "{{host}}", "A"),
            f.t(f'clamp(100 * predict_linear({mem_avail}[30m], 3600) / node_memory_MemTotal_bytes{{{N}}}, 0, 100)', "{{host}} projected +1 h", "B")],
                 0, y, 8, 8, unit="percent", minimum=0, maximum=100, overrides=f.PROJECTION,
                 thresholds=f.steps((f.RED, None), (f.AMBER, 20), (f.GREEN, 30)), threshold_style="dashed"),
        f.series("Lowest disk free (dashed: projected 4 h)", [
            f.t(f'min by (host) (100 * {disk_avail} / node_filesystem_size_bytes{{{N}, {FS}}})', "{{host}}", "A"),
            f.t(f'clamp(min by (host) (100 * predict_linear({disk_avail}[1h], 4 * 3600) / node_filesystem_size_bytes{{{N}, {FS}}}), 0, 100)', "{{host}} projected +4 h", "B")],
                 8, y, 8, 8, unit="percent", minimum=0, maximum=100, overrides=f.PROJECTION,
                 thresholds=f.steps((f.RED, None), (f.AMBER, 15), (f.GREEN, 25)), threshold_style="dashed"),
        f.series("GPU memory used (dashed: projected 30 min)", [
            f.t(f'nvml_memory_used_bytes{{{G}}} / nvml_memory_total_bytes{{{G}}}', "B200", "A"),
            f.t(f'clamp(predict_linear(nvml_memory_used_bytes{{{G}}}[15m], 1800) / nvml_memory_total_bytes{{{G}}}, 0, 1)', "B200 projected +30 min", "B")],
                 16, y, 8, 8, unit="percentunit", minimum=0, maximum=1, overrides=f.PROJECTION,
                 thresholds=f.steps((f.GREEN, None), (f.AMBER, 0.85), (f.RED, 0.95)), threshold_style="dashed"),
    ]
    y += 8

    # ------------------------------------------------------------ 3. incident management
    p.append(f.row("3 · Incident management: alert rules and availability", y)); y += 1
    p.append({"id": next(f._ids), "type": "alertlist", "title": "Ops Pre-flight alert rules (live state)",
              "gridPos": {"x": 0, "y": y, "w": 12, "h": 10},
              "options": {"viewMode": "list", "groupMode": "default", "groupBy": [], "maxItems": 20, "sortOrder": 1,
                          "dashboardAlerts": False, "alertName": "", "alertInstanceLabelFilter": "",
                          "folder": {"uid": folder_uid, "title": "Ops Pre-flight"} if folder_uid else None,
                          "stateFilter": {"firing": True, "pending": True, "noData": True, "normal": True,
                                          "error": True, "recovering": True}}})
    p.append(f.panel("Availability, last 24 h", "state-timeline", [
        f.t(f'min(up{{{N}}})', "DGX host", "A"), f.t(f'min(up{{{G}}})', "GPU telemetry", "B")], 12, y, 12, 5,
        thresholds=f.steps((f.RED, None), (f.GREEN, 1)), color={"mode": "thresholds"},
        mappings=up_map, options={"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                                  "legend": {"showLegend": False}}))
    p.append(text("When an alert fires",
                  "1. Alertmanager or Grafana sends it to the notifier, which opens an incident and messages on-call.\n"
                  "2. **Ack** → `POST /incidents/<id>/ack`, **assign** → `/assign`, **resolve** with a note → `/resolve`.\n"
                  "3. The timeline, time to acknowledge and time to resolve are recorded, and a postmortem is written.\n\n"
                  "Runbooks: [proactive ops](https://github.com/Benzene071106/internship-/blob/main/docs/proactive_ops.md) · "
                  "[drills](https://github.com/Benzene071106/internship-/blob/main/docs/evidence/drills.md)",
                  12, y + 5, 12, 5))
    y += 10

    # ------------------------------------------------------------ 4. resource governance
    p.append(f.row("4 · Resource governance: who may use the GPU, and when", y)); y += 1
    p.append(f.panel("Measured-run gate, last 24 h", "state-timeline", [f.t(f"max({GATE})", "gate", "A")], 0, y, 12, 5,
                     thresholds=f.steps((f.AMBER, None), (f.GREEN, 1)), color={"mode": "thresholds"},
                     mappings=[{"type": "value", "options": {"0": {"text": "Closed: GPU busy", "color": f.AMBER},
                                                             "1": {"text": "Open", "color": f.GREEN}}}],
                     options={"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "legend": {"showLegend": False}},
                     description=f"A measured run starts only when GPU memory <= {GATE_MIB} MiB and utilisation < 30% (3 samples)"))
    p.append(f.stat("GPU free for measured runs (24 h)", f"avg_over_time(max({GATE})[24h:1m])", 12, y, 6,
                    unit="percentunit", decimals=0, thresholds=f.steps((f.AMBER, None), (f.GREEN, 0.5))))
    p.append(f.stat("GPU busy share (24 h)", f'avg_over_time(max(nvml_gpu_utilization_percent{{{G}}} >= bool 30)[24h:1m])',
                    18, y, 6, unit="percentunit", decimals=0, thresholds=f.steps((f.GREEN, None), (f.AMBER, 0.5))))
    p.append(text("Tenant policy and its measured effect",
                  "**Per-tenant controls in the gateway:** in-flight burst cap (16 for the flooding tenant), daily token "
                  "budgets with HTTP 429 and Retry-After, per-tenant usage reports.\n\n"
                  "**Measured on this B200 (17 Dec 2026, one session, Qwen3-32B-FP8):** the cap lowered the protected "
                  "tenant's end-to-end p95 by **37.2%** (flood 100) and **50.3%** (flood 150); the flooding tenant was "
                  "served **8.0%** and **5.3%** of its requests. "
                  "[Evidence](https://github.com/Benzene071106/internship-/blob/main/docs/evidence/dgx_fairness.md)",
                  12, y + 4, 12, 5))
    y += 9

    return {
        "schemaVersion": 41, "title": "Ops | Fleet", "uid": "ops-fleet",
        "description": ("Ops Pre-flight on the DGX B200: the four Track 5 pillars, live from the DGX's node and NVML "
                        "exporters, plus vLLM serving metrics while a server runs. Dashed lines are projections. Gateway panels are in the Docker demo dashboard."),
        "tags": ["ops", "fleet", "track5"], "timezone": "browser", "refresh": "30s", "graphTooltip": 1,
        "time": {"from": "now-24h", "to": "now"},
        "links": [{"title": "Evidence index", "type": "link", "targetBlank": True,
                   "url": "https://github.com/Benzene071106/internship-/blob/main/docs/evidence/INDEX.md"}],
        "templating": {"list": [{"name": "datasource", "label": "Prometheus", "type": "datasource",
                                 "query": "prometheus", "current": {}, "hide": 0}]},
        "panels": p,
    }


if __name__ == "__main__":
    json.dump(build(sys.argv[1] if len(sys.argv) > 1 else ""), sys.stdout, indent=2, ensure_ascii=False)
