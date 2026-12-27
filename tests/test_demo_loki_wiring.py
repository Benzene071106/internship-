"""Keep Compose log producers and Alloy mounts aligned."""

import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import parse_qs, urlsplit

import yaml


DEMO = Path(__file__).resolve().parents[1] / "monitoring" / "demo"


def test_fleet_log_volumes_match_the_alloy_config():
    compose = yaml.safe_load((DEMO / "compose.yml").read_text(encoding="utf-8"))
    config = (DEMO / "config.alloy").read_text(encoding="utf-8")
    producer = {"gateway": "demo", "notifier": "notifier", "mock-backend": "demo"}
    volumes = {}
    for service, settings in compose["services"].items():
        for entry in settings.get("volumes", []):
            source, target, *access = entry.split(":")
            volumes.setdefault(source, []).append((service, target, (access or ["rw"])[0]))

    jobs = dict(re.findall(r'service = "([^"]+)", __path__ = "([^"]+)"', config))
    assert jobs.keys() == producer.keys() and config.count("__path__") == len(jobs)
    for name, pattern in jobs.items():
        volume = f"fleet-logs-{name}"
        path = PurePosixPath(pattern)
        directory = f"/var/log/fleet/{name}"
        assert path == PurePosixPath(directory, "*.log")
        assert volume in compose["volumes"]
        assert sorted(volumes[volume]) == sorted([
            (producer[name], directory, "rw"),
            ("alloy", directory, "ro"),
        ])

    alloy = compose["services"]["alloy"]
    storage, = (argument.split("=")[1] for argument in alloy["command"] if argument.startswith("--storage.path="))
    assert volumes["alloy-data"] == [("alloy", storage, "rw")]
    # Its web page can stop log collection and shows the configuration, so it stays inside the container.
    assert not alloy.get("ports") and not any("listen-addr" in argument for argument in alloy["command"])
    assert "--disable-reporting" in alloy["command"] and alloy["user"] != "0:0"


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
