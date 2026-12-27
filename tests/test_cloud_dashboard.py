import json
import re

from monitoring.dashboards import build_cloud
from monitoring.dgx import cloud_rules

LIVE_JOBS = re.compile(r'job="(node|nvml|vllm)"')
ABSENT_SOURCES = ("gateway_", "incidents_", "ALERTS", "absent(")


def queries(dashboard):
    return [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]


def test_every_query_uses_only_scrape_jobs_the_dgx_runs():
    exprs = queries(build_cloud.build("f"))
    assert exprs
    for expr in exprs:
        assert LIVE_JOBS.search(expr), expr
        assert not any(source in expr for source in ABSENT_SOURCES), expr


def test_four_pillars_are_present_in_order():
    rows = [p["title"] for p in build_cloud.build("f")["panels"] if p["type"] == "row"]
    assert [row.split(" · ")[0] for row in rows] == ["1", "2", "3", "4"]
    for word in ("observability", "Proactive", "Incident", "governance"):
        assert any(word in row for row in rows)


def test_no_placeholder_text_and_alert_list_points_at_the_rule_folder():
    dashboard = build_cloud.build("folder-uid")
    text = json.dumps(dashboard)
    for phrase in ("No data", "not connected", "No gateway traffic", "No vLLM"):
        assert phrase not in text
    alertlist = [p for p in dashboard["panels"] if p["type"] == "alertlist"]
    assert alertlist and alertlist[0]["options"]["folder"]["uid"] == "folder-uid"


def test_gate_matches_the_launcher():
    assert build_cloud.GATE_MIB == 2048
    with open("scripts/dgx_fairness.sh", encoding="utf-8") as script:
        assert "10#$memory <= 2048" in script.read()


def test_rules_are_well_formed_and_use_live_metrics():
    rules = cloud_rules.build("folder", "ds")
    names = [r["title"] for r in rules]
    assert len(names) == len(set(names)) == 12
    assert {"HostDiskWillFillIn4h", "HostMemoryWillExhaustIn1h"} <= set(names)
    for rule in rules:
        query, threshold = rule["data"]
        assert query["datasourceUid"] == "ds" and threshold["datasourceUid"] == "__expr__"
        assert LIVE_JOBS.search(query["model"]["expr"])
        assert rule["condition"] == threshold["refId"] == "C"
        assert rule["labels"]["severity"] in {"page", "ticket", "warning"}


def test_vllm_panels_and_rules_exist_and_missing_data_never_alerts():
    dashboard = build_cloud.build("f")
    vllm_panels = [p for p in dashboard["panels"] if any('job="vllm"' in t["expr"] for t in p.get("targets", []))]
    assert {p["title"] for p in vllm_panels} >= {"vLLM requests running and waiting", "Time to first token p95"}
    assert all(p["fieldConfig"]["defaults"].get("noValue") for p in vllm_panels)
    rules = {r["title"]: r for r in cloud_rules.build("folder", "ds")}
    for name in ("VLLMKVCacheWillSaturate", "VLLMQueueBuilding", "VLLMTTFTp95High"):
        assert rules[name]["noDataState"] == "OK" and 'job="vllm"' in rules[name]["data"][0]["model"]["expr"]
