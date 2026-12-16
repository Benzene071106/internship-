"""The Fleet dashboard JSON matches its generator and is well formed."""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "monitoring" / "dashboards" / "build_fleet.py"
JSON = ROOT / "monitoring" / "demo" / "dashboards" / "fleet.json"


def test_committed_json_matches_generator():
    generated = subprocess.run([sys.executable, str(BUILD)], capture_output=True, text=True, check=True).stdout
    assert json.loads(generated) == json.loads(JSON.read_text(encoding="utf-8")), \
        "run: python monitoring/dashboards/build_fleet.py > monitoring/demo/dashboards/fleet.json"


def test_dgx_dashboard_uses_only_host_and_nvml_sources():
    generated = subprocess.run([sys.executable, str(BUILD), "--dgx"],
                               capture_output=True, check=True).stdout
    path = ROOT / "monitoring" / "dgx" / "dashboards" / "fleet.json"
    assert path.read_bytes() == generated
    dashboard = json.loads(generated)
    assert dashboard["uid"] == "ops-fleet-dgx"
    assert {p["title"] for p in dashboard["panels"] if p["type"] == "row"} == {"Hosts", "GPU tier"}
    assert [var["name"] for var in dashboard["templating"]["list"]] == ["datasource", "host"]
    assert b"not connected" not in generated.lower()
    queries = [target["expr"] for p in dashboard["panels"] for target in p.get("targets", [])]
    for query in queries:
        assert 'job="node"' in query or 'job="nvml"' in query
        for job, labels in re.findall(r"\b(node|nvml)_\w+(?:\{([^{}]*)\})?", query):
            assert f'job="{job}"' in labels.split(","), query
    assert 'min(up{job="nvml"})' in queries


def test_layout_and_targets():
    dashboard = json.loads(JSON.read_text(encoding="utf-8"))
    panels = dashboard["panels"]
    assert len({p["id"] for p in panels}) == len(panels)
    cells = set()
    for p in panels:
        g = p["gridPos"]
        assert g["x"] + g["w"] <= 24
        for x in range(g["x"], g["x"] + g["w"]):
            for y in range(g["y"], g["y"] + g["h"]):
                assert (x, y) not in cells, p["title"]
                cells.add((x, y))
        if p["type"] != "row":
            assert p["targets"] and all(t["expr"].strip() for t in p["targets"]), p["title"]
            assert p["datasource"]["uid"] == ("${loki}" if p["type"] == "logs" else "${datasource}")
    rows = [p["title"] for p in panels if p["type"] == "row"]
    logs = [p for p in panels if p["type"] == "logs"]
    assert logs and all("(or)" not in t["expr"] and "|" in t["expr"] for p in logs for t in p["targets"])
    assert rows == ["Hosts", "GPU tier", "Serving SLOs", "Alerts and incidents", "Tenant governance", "Logs"]
    # The status strip sits above the first row and answers "is anything wrong right now?"
    strip = [p for p in panels if p["type"] == "stat" and p["gridPos"]["y"] == 0]
    assert [p["title"] for p in strip] == ["Hosts down", "Paging alerts", "Open incidents", "Worst TTFT p95 vs SLO",
                                           "Request rate", "5xx errors", "Rejected by policy"]
    assert sum(p["gridPos"]["w"] for p in strip) == 24


def test_slo_lines_come_from_config():
    import yaml

    targets = {float(c["ttft_p95_s"]) for c in yaml.safe_load(
        (ROOT / "configs" / "slos.yaml").read_text(encoding="utf-8"))["targets"].values()}
    dashboard = json.loads(JSON.read_text(encoding="utf-8"))
    ttft = next(p for p in dashboard["panels"] if p["title"].startswith("TTFT p95 by group"))
    lines = {float(t["expr"][len("vector("):-1]) for t in ttft["targets"] if t["expr"].startswith("vector(")}
    assert lines == targets


def test_demo_prometheus_scrapes_hosts_and_loads_predictive_rules():
    import yaml

    config = yaml.safe_load((ROOT / "monitoring" / "demo" / "prometheus.yml").read_text(encoding="utf-8"))
    assert "/etc/prometheus/predictive.yml" in config["rule_files"]
    assert any(job["job_name"] == "node" for job in config["scrape_configs"])
