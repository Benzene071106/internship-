"""Grafana-managed alert rules for the DGX host and GPU, in Grafana's provisioning format.

The host and GPU rules use only node_exporter and NVML metrics. The three VLLM rules need the DGX Prometheus
to scrape vLLM (job="vllm", see monitoring/dgx/prom.example.yml); vLLM exists only while a run is serving, so
missing data means "no server" and is treated as OK, never as an alert. HostDiskWillFillIn4h,
HostMemoryWillExhaustIn1h, VLLMKVCacheWillSaturate and VLLMQueueBuilding mirror monitoring/rules/predictive.yml.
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
    ("GPUHardwareError",
     'max(increase(nvml_xid_errors_total{job="nvml",kind="critical"}[10m])'
     ' or increase(nvml_ecc_errors_total{job="nvml",type="uncorrected"}[10m]))',
     "gt", 0, "0s", "page", "OK", "The GPU reported a critical XID or a new uncorrectable memory error."),
    ("GPUUnreadable", 'min(nvml_gpu_readable{job="nvml"})', "lt", 1, "1m", "page", "OK",
     "The exporter runs but NVML can no longer read the GPU."),
    ("HostCPUSaturated",
     '100 * (1 - avg(rate(node_cpu_seconds_total{job="node",mode="idle"}[5m])))',
     "gt", 90, "15m", "ticket", "OK", "Host CPU has been above 90% busy for 15 minutes."),
    ("VLLMKVCacheWillSaturate",
     'max((vllm:kv_cache_usage_perc{job="vllm"} > bool 0.60)'
     ' * (predict_linear(vllm:kv_cache_usage_perc{job="vllm"}[5m], 600) > bool 0.95))',
     "gt", 0, "2m", "page", "OK", "The vLLM KV cache is on track to saturate within 10 minutes; preemptions and TTFT spikes follow."),
    ("VLLMQueueBuilding",
     'max((vllm:num_requests_waiting{job="vllm"} > bool 8) * (deriv(vllm:num_requests_waiting{job="vllm"}[5m]) > bool 0))',
     "gt", 0, "5m", "ticket", "OK", "The vLLM waiting queue has grown for 5 minutes; a latency SLO burn is likely next."),
    ("VLLMTTFTp95High",
     'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{job="vllm"}[5m])))',
     "gt", 5, "5m", "warning", "OK", "Time to first token p95 has been above 5 s (the loosest group SLO) for 5 minutes."),
]

# Rules whose runbook has another name, because the same steps serve the rules in monitoring/rules.
RUNBOOKS = {"NVMLExporterDown": "ScrapeTargetDown", "GPUUnreadable": "GPUHardwareError", "VLLMKVCacheWillSaturate": "KVCacheWillSaturateIn10m",
            "VLLMQueueBuilding": "RequestQueueBuilding", "VLLMTTFTp95High": "GatewayTTFTBurn"}


def rule(folder_uid, datasource_uid, name, expr, op, value, hold, severity, no_data, summary):
    return {
        "title": name, "ruleGroup": GROUP, "folderUID": folder_uid, "condition": "C", "for": hold,
        "noDataState": no_data, "execErrState": "Error",
        "labels": {"severity": severity, "team": "ops-preflight"},
        "annotations": {"summary": summary,
                        "runbook_url": f"https://github.com/Benzene071106/internship-/blob/main/docs/runbooks/{RUNBOOKS.get(name, name)}.md"},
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
