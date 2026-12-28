import csv
import json

from scripts import eval_predictive_alerts as alerts
from scripts import export_gc_metrics as export


def test_synthetic_csv_replays_for_hold_and_false_alarm(tmp_path):
    path = tmp_path / "sample.csv"
    disk = {"fstype": "ext4", "mountpoint": "/test"}
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(export.FIELDS)
        for ts in range(0, 20000, 60):
            available = max(10, 100 - ts / 50) if ts < 4800 else 90
            for name, value in (("node_filesystem_avail_bytes", available), ("node_filesystem_size_bytes", 1000)):
                writer.writerow([name, json.dumps(disk), ts, value, 60, "SYNTHETIC"])
    result = alerts.replay(*alerts.read_series(path), alerts.load_rules(alerts.ROOT / "monitoring/rules/predictive.yml"))
    assert result["label"] == "MODELED"
    assert result["false_alarms"] == 1
    assert len(result["fired"]) == 1
    assert result["fired"][0]["timestamp"] == 4200
    assert result["eligible_series_hours"]["KVCacheWillSaturateIn10m"] == 0


def test_synthetic_range_response(monkeypatch):
    from io import BytesIO

    class Client:
        def open(self, request, timeout):
            assert request.full_url == "https://example.invalid/api/v1/query_range?query=nvml_gpu_utilization_percent&start=400&end=4000&step=60"
            return BytesIO(json.dumps({"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": "nvml_gpu_utilization_percent", "host": "fixture"}, "values": [[400, "8"]]}
            ]}}).encode())

    monkeypatch.setattr(export, "build_opener", lambda handler: Client())
    assert list(export.fetch("https://example.invalid", {}, "nvml_gpu_utilization_percent", 4000, 1, 60)) == [
        ("nvml_gpu_utilization_percent", '{"host":"fixture"}', 400, "8", 60, "MEASURED")
    ]
    assert alerts.future_outcome([0, 60], {0: 4, 60: 3}, 0, 120, 60, "<", 0) == "unknown"


def test_the_read_token_may_come_from_a_file(monkeypatch, tmp_path, capsys):
    import pytest

    sent = []
    monkeypatch.setattr(export, "metrics", lambda dashboard: ["up"])
    monkeypatch.setattr(export, "fetch", lambda base, headers, *rest: sent.append(headers["Authorization"]) or [])
    monkeypatch.setenv("GC_URL", "https://metrics.invalid")
    for name in ("GC_READ_TOKEN", "GC_USER"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "token").write_text("from-file\n", encoding="utf-8")
    monkeypatch.setenv("GC_READ_TOKEN_FILE", str(tmp_path / "token"))
    monkeypatch.setattr("sys.argv", ["export", "--out", str(tmp_path / "out.csv")])
    export.main()
    assert sent == ["Bearer from-file"]
    monkeypatch.setenv("GC_READ_TOKEN", "also-here")
    with pytest.raises(SystemExit):
        export.main()
    assert "Set only one" in capsys.readouterr().err
