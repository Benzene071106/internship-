"""Keep the Compose alert and incident scrape paths connected."""

from pathlib import Path

import yaml


DEMO = Path(__file__).resolve().parents[1] / "monitoring" / "demo"


def config(name):
    return yaml.safe_load((DEMO / name).read_text(encoding="utf-8"))


def test_demo_routes_alerts_and_scrapes_incidents():
    services = config("compose.yml")["services"]
    prometheus = config("prometheus.yml")
    manager = config("alertmanager.yml")
    receiver = next(row for row in manager["receivers"] if row["name"] == manager["route"]["receiver"])

    assert prometheus["alerting"]["alertmanagers"] == [
        {"static_configs": [{"targets": ["alertmanager:9093"]}]}
    ]
    assert receiver["webhook_configs"] == [{"url": "http://notifier:8010/alerts", "send_resolved": True}]
    notifier = next(job for job in prometheus["scrape_configs"] if job["job_name"] == "notifier")
    assert notifier["static_configs"] == [{"targets": ["notifier:8010"]}]
    assert notifier.get("metrics_path", "/metrics") == "/metrics"
    assert [item["type"] for item in config("notifier.yml")["channels"]] == ["file"]
    assert "incidents.notify" in " ".join(services["notifier"]["command"])
    for name in ("alertmanager", "notifier"):
        assert all(port.startswith("127.0.0.1:") for port in services[name].get("ports", []))


def test_prometheus_lists_and_mounts_demo_rule_files():
    mounts = config("compose.yml")["services"]["prometheus"]["volumes"]
    sources = {target: source for source, target, _ in (item.split(":") for item in mounts)}
    rules = set(config("prometheus.yml")["rule_files"])
    assert rules == {f"/etc/prometheus/{name}.yml" for name in ("rules", "predictive", "availability")}
    for rule in rules:
        assert config(sources[rule])["groups"]
