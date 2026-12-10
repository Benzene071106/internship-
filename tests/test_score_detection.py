import json
from pathlib import Path

import pytest

from eval.score_detection import main, score


STARTED = "1970-01-01T00:01:40Z"


def alert(fingerprint, group, *, kind=None, status="firing", start=STARTED,
          name="GatewayTTFTBurn", probe="0", end="1970-01-01T00:02:00Z"):
    labels = dict(alertname=name, group=group, probe=probe, severity="page")
    if kind is not None:
        labels["incident_type"] = kind
    return dict(status=status, labels=labels, startsAt=start, endsAt=end,
                fingerprint=fingerprint)


def capture(path: Path, events):
    with path.open("w", encoding="utf-8") as file:
        for timestamp, alerts, *truncated in events:
            envelope = dict(received_ts=timestamp,
                            payload=dict(version="4", receiver="incidents", groupKey="synthetic",
                                         truncatedAlerts=truncated[0] if truncated else 0, alerts=alerts,
                                         status="firing"))
            print(json.dumps(envelope), file=file)
    return path


def truth(path, text, group_field="group"):
    path.write_text(f"incident_id,type,{group_field},start_ts,end_ts\n" + text, encoding="utf-8")
    return path


def test_hand_scored_metrics_and_per_type_counts(tmp_path):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,100,120\nb,crash,B,105,124\nc,burst,A,130,140\n")
    alerts = capture(tmp_path / "alerts.jsonl", [
        (106, [alert("a", "A")]),  # Out-of-order capture still uses first receipt.
        (104, [alert("a", "A"), alert("probe", "A", probe="1")]),
        (115, [alert("b", "B"), alert("dog", "B", name="Watchdog")]),
        (117, [alert("mistyped", "B", kind="burst")]),
        (122, [alert("a", "A", status="resolved")]),
    ])
    result = score(ground, alerts, compression=60)
    all_ = result["overall"]
    assert [all_[key] for key in ("true_positives", "false_positives", "false_negatives")] == [2, 1, 1]
    assert all_["precision"] == all_["recall"] == pytest.approx(2 / 3)
    assert all_["firing_deliveries"] == 4 and all_["alert_episodes"] == 3
    assert all_["alert_compression_ratio"] == pytest.approx(4 / 3)
    assert all_["mttd"]["wall_seconds"] == {"mean": 7, "median": 7, "p90": 10}
    assert all_["mttd"]["trace_equivalent_seconds"] == {"mean": 420, "median": 420, "p90": 600}
    assert all_["mttr"]["wall_seconds"]["mean"] == 22 and all_["recoveries_observed"] == 1
    burst, crash = [result["by_incident_type"][kind] for kind in ("burst", "crash")]
    assert burst["recall"] == burst["precision"] == 0.5
    assert crash["recall"] == crash["precision"] == 1
    assert result["missed_incident_ids"] == ["c"]
    assert result["detections"][0]["detection_wall_s"] == 4


def test_trace_relative_truth_uses_origin_and_factor_and_excludes_end(tmp_path):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,60,180\nb,crash,B,60,180\n", "tenant")
    alerts = capture(tmp_path / "alerts.jsonl", [
        (1002, [alert("a", "A")]),
        (1003, [alert("b", "B")]),  # Right edge: incident has ended.
    ])
    result = score(ground, alerts, compression=60, trace_origin_wall=1000)
    assert result["ground_truth_time_basis"] == "trace-relative"
    assert result["overall"]["mttd"]["wall_seconds"]["mean"] == 1
    assert result["overall"]["mttd"]["trace_equivalent_seconds"]["mean"] == 60
    assert result["missed_incident_ids"] == ["b"]
    assert result["unclassified_alerts"]["false_positives"] == 1


def test_overlapping_typed_alert_can_reassign_earlier_generic_match(tmp_path):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,100,120\nb,crash,A,105,124\n")
    alerts = capture(tmp_path / "alerts.jsonl", [
        (110, [alert("generic", "A")]), (111, [alert("typed", "A", kind="burst")]),
    ])
    result = score(ground, alerts, compression=1)
    assert result["overall"]["precision"] == result["overall"]["recall"] == 1
    assert [(entry["incident_id"], entry["detection_wall_s"]) for entry in result["detections"]] == [
        ("b", 5), ("a", 11)]


def test_new_episode_same_fingerprint_and_early_resolution(tmp_path):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,100,120\nb,burst,A,130,140\n")
    alerts = capture(tmp_path / "alerts.jsonl", [
        (102, [alert("same", "A")], 3),
        (112, [alert("same", "A", status="resolved", end="1970-01-01T00:01:50Z")]),
        (125, [alert("same", "A", status="resolved", end="1970-01-01T00:01:50Z")]),
        (132, [alert("same", "A", start="1970-01-01T00:02:10Z")]),
        (142, [alert("resolved-only", "A", status="resolved")]),
    ])
    result = score(ground, alerts, compression=1)
    assert result["capture_has_truncation"] and result["truncated_alert_entries"] == 3
    assert result["overall"]["true_positives"] == 2
    assert result["overall"]["mttr"] is None and result["overall"]["recoveries_observed"] == 0


def test_empty_capture_and_cli(tmp_path, monkeypatch, capsys):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,100,120\n")
    alerts = capture(tmp_path / "alerts.jsonl", [])
    monkeypatch.setattr("sys.argv", ["score_detection", "--truth", str(ground), "--alerts", str(alerts),
                                    "--compression", "1"])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["overall"]["precision"] is None
    assert result["overall"]["recall"] == 0
    assert result["overall"]["alert_compression_ratio"] is None


@pytest.mark.parametrize("factor", [0, -1, float("nan"), float("inf")])
def test_invalid_compression_fails_before_reading_files(tmp_path, factor):
    with pytest.raises(ValueError, match="compression"):
        score(tmp_path / "absent.csv", tmp_path / "absent.jsonl", compression=factor)


@pytest.mark.parametrize("rows", ["a,burst,A,120,100\n",
                                  "a,burst,A,100,120\na,burst,A,130,140\n"])
def test_invalid_ground_truth_fails_loudly(tmp_path, rows):
    ground = truth(tmp_path / "ground.csv", rows)
    alerts = capture(tmp_path / "alerts.jsonl", [])
    with pytest.raises(ValueError, match="invalid ground-truth row"):
        score(ground, alerts, compression=1)


def test_missing_receipt_timestamp_cannot_be_replaced_by_alert_start(tmp_path):
    ground = truth(tmp_path / "ground.csv", "a,burst,A,100,120\n")
    alerts = tmp_path / "alerts.jsonl"
    alerts.write_text(json.dumps({"payload": {"alerts": [alert("a", "A")]}}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="capture at line 1"):
        score(ground, alerts, compression=1)
