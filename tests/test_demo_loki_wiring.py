"""Keep Compose log producers and Promtail mounts aligned."""

import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import parse_qs, urlsplit

import yaml


DEMO = Path(__file__).resolve().parents[1] / "monitoring" / "demo"


def test_fleet_log_volumes_match_promtail_globs():
    compose = yaml.safe_load((DEMO / "compose.yml").read_text(encoding="utf-8"))
    promtail = yaml.safe_load((DEMO / "promtail-config.yml").read_text(encoding="utf-8"))
    producer = {"gateway": "demo", "notifier": "notifier", "mock-backend": "demo"}
    volumes = {}
    for service, config in compose["services"].items():
        for entry in config.get("volumes", []):
            source, target, *access = entry.split(":")
            volumes.setdefault(source, []).append((service, target, (access or ["rw"])[0]))

    jobs = [target["labels"] for job in promtail["scrape_configs"] for target in job["static_configs"]]
    assert {job["service"] for job in jobs} == producer.keys()
    for job in jobs:
        name = job["service"]
        volume = f"fleet-logs-{name}"
        path = PurePosixPath(job["__path__"])
        directory = f"/var/log/fleet/{name}"
        assert path == PurePosixPath(directory, "*.log")
        assert volume in compose["volumes"]
        assert sorted(volumes[volume]) == sorted([
            (producer[name], directory, "rw"),
            ("promtail", directory, "ro"),
        ])

    positions = PurePosixPath(promtail["positions"]["filename"])
    assert volumes["promtail-positions"] == [("promtail", str(positions.parent), "rw")]


def test_one_click_from_metric_to_trace_to_log():
    sources = {}
    for path in (DEMO / "provisioning/datasources").glob("*.yml"):
        for source in yaml.safe_load(path.read_text(encoding="utf-8"))["datasources"]:
            sources[source["uid"]] = source
    exemplar, = sources["ops-demo-prometheus"]["jsonData"]["exemplarTraceIdDestinations"]
    assert exemplar["name"] == "trace_id"
    # Grafana reads $$ in this file as $. Its own data source link sends a Tempo query type, which Jaeger does not know.
    pane, = json.loads(parse_qs(urlsplit(exemplar["url"]).query)["panes"][0]).values()
    assert pane["datasource"] == "ops-demo-jaeger"
    assert pane["queries"] == [{"refId": "A", "query": "$${__value.raw}"}]
    derived, = sources["ops-demo-loki"]["jsonData"]["derivedFields"]
    assert derived["datasourceUid"] == "ops-demo-jaeger"
    line = json.dumps({"group": "a", "otel_trace_id": "0af7651916cd43dd8448eb211c80319c"})
    assert re.search(derived["matcherRegex"], line)[1] == "0af7651916cd43dd8448eb211c80319c"
    assert sources["ops-demo-jaeger"]["jsonData"]["tracesToLogsV2"]["datasourceUid"] == "ops-demo-loki"
    compose = yaml.safe_load((DEMO / "compose.yml").read_text(encoding="utf-8"))["services"]
    assert "--enable-feature=exemplar-storage" in compose["prometheus"]["command"]
    assert compose["grafana"]["environment"]["GF_USERS_VIEWERS_CAN_EDIT"] == "true", "without it Explore is refused"
    panels = json.loads((DEMO / "dashboards/fleet.json").read_text(encoding="utf-8"))["panels"]
    assert any(target.get("exemplar") for panel in panels for target in panel.get("targets", []) if panel["title"].startswith("TTFT"))
