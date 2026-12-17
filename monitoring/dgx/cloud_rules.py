"""Grafana-managed alert rules for the DGX host and GPU, in Grafana's provisioning format.

The DGX Prometheus sends only node_exporter and NVML metrics to Grafana Cloud, so these rules use
nothing else. HostDiskWillFillIn4h and HostMemoryWillExhaustIn1h mirror monitoring/rules/predictive.yml.
Each expression yields one 0/1 (or numeric) series; the threshold step fires on it.
"""
import json
import sys

FS = 'fstype!~"tmpfs|overlay|squashfs|ramfs|nsfs"'
FOLDER_TITLE = "Ops Pre-flight"
GROUP = "dgx-proactive"

RULES = [
    ("DGXHostDown", 'min(up{job="node"})', "lt", 1, "2m", "page", "NoData",
     "The DGX node exporter is not answering."),
    ("NVMLExporterDown", 'min(up{job="nvml"})', "lt", 1, "5m", "warning", "NoData",
     "GPU telemetry from the NVML exporter has stopped."),
    ("HostDiskWillFillIn4h",
     f'max((node_filesystem_avail_bytes{{job="node",{FS}}} / node_filesystem_size_bytes{{job="node",{FS}}} < bool 0.25)'
     f' * (predict_linear(node_filesystem_avail_bytes{{job="node",{FS}}}[1h], 4 * 3600) < bool 0))',
     "gt", 0, "10m", "ticket", "OK", "A filesystem is below 25% free and is projected to fill within 4 h."),
    ("HostMemoryWillExhaustIn1h",
     'max((node_memory_MemAvailable_bytes{job="node"} / node_memory_MemTotal_bytes{job="node"} < bool 0.20)'
     ' * (predict_linear(node_memory_MemAvailable_bytes{job="node"}[30m], 3600) < bool 0))',
     "gt", 0, "10m", "ticket", "OK", "Host memory is below 20% available and is projected to run out within 1 h."),
    ("GPUMemoryWillFillIn30m",
     'max((nvml_memory_used_bytes{job="nvml"} / nvml_memory_total_bytes{job="nvml"} > bool 0.85)'
     ' * (predict_linear(nvml_memory_used_bytes{job="nvml"}[15m], 1800) > bool nvml_memory_total_bytes{job="nvml"}))',
     "gt", 0, "5m", "warning", "OK", "GPU memory is above 85% and is projected to fill within 30 min."),
    ("GPUClockThrottled",
     'sum(nvml_clocks_event_reason{job="nvml",reason=~"sw_thermal_slowdown|hw_thermal_slowdown|hw_slowdown|hw_power_brake_slowdown"})',
     "gt", 0, "5m", "warning", "OK", "The GPU is slowing its clocks for thermal or power reasons."),
    ("HostCPUSaturated",
     '100 * (1 - avg(rate(node_cpu_seconds_total{job="node",mode="idle"}[5m])))',
     "gt", 90, "15m", "ticket", "OK", "Host CPU has been above 90% busy for 15 minutes."),
]


def rule(folder_uid, datasource_uid, name, expr, op, value, hold, severity, no_data, summary):
    return {
        "title": name, "ruleGroup": GROUP, "folderUID": folder_uid, "condition": "C", "for": hold,
        "noDataState": no_data, "execErrState": "Error",
        "labels": {"severity": severity, "team": "ops-preflight"},
        "annotations": {"summary": summary,
                        "runbook_url": "https://github.com/Benzene071106/internship-/blob/main/docs/proactive_ops.md"},
        "data": [
            {"refId": "A", "datasourceUid": datasource_uid, "relativeTimeRange": {"from": 3600, "to": 0},
             "model": {"refId": "A", "expr": expr, "instant": True, "range": False}},
            {"refId": "C", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
             "model": {"refId": "C", "type": "threshold", "expression": "A",
                       "conditions": [{"evaluator": {"type": op, "params": [value]}}]}},
        ],
    }


def build(folder_uid, datasource_uid="grafanacloud-prom"):
    return [rule(folder_uid, datasource_uid, *spec) for spec in RULES]


if __name__ == "__main__":
    json.dump(build(sys.argv[1] if len(sys.argv) > 1 else "FOLDER_UID"), sys.stdout, indent=2)
