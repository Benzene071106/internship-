"""Keep Compose log producers and Promtail mounts aligned."""

from pathlib import Path, PurePosixPath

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
