"""CPU-only coverage for the correctness queue and measurement isolation."""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from time import monotonic, sleep

import pytest

from b200 import functional_mode, make_rate_baseline, night_queue
from analysis import spatial
from b200.publish_results import publish
from b200.queue_notifications import Notifications
from live.replay_stream import read_jsonl
from live.signals import read_rows
from replay.plan import read_capacity
from scripts.run_report import build
from twin.f1_curves import load_csv_rows
from twin.f1_validation import load_sweep
from twinpipe.b200_import import import_points
from twinpipe.curves import load_points


@pytest.mark.parametrize(("name", "value"), [
    ("FUNC_MIN_FREE_MIB", "59999"), ("FUNC_MIN_FREE_MIB", "140001"), ("FUNC_MIN_FREE_MIB", "09"),
    ("FUNC_GPU_UTIL", "0.299"), ("FUNC_GPU_UTIL", "0.55001"), ("FUNC_GPU_UTIL", "NaN"),
    ("FUNC_MAX_MINUTES", "0"), ("FUNC_MAX_MINUTES", "121"), ("FUNC_MAX_MINUTES", "1.5"),
    ("DRY_RUN", "1"), ("DRY_GPU_MEMORY_LIMIT_MIB", ""), ("FORCE", "1"),
])
def test_configuration_rejects_bad_values(name, value):
    with pytest.raises(ValueError, match=name):
        functional_mode.settings({name: value})


@pytest.mark.parametrize(("minimum", "util", "minutes"), [
    ("60000", "0.30", "1"), ("140000", "0.55", "120"), ("90000", "0.45", "90"),
])
def test_configuration_accepts_bounds(minimum, util, minutes):
    assert functional_mode.settings({
        "FUNC_MIN_FREE_MIB": minimum, "FUNC_GPU_UTIL": util, "FUNC_MAX_MINUTES": minutes,
    }) == dict(functional_mode.MARKERS, func_min_free_mib=int(minimum),
               func_gpu_util=util, func_max_minutes=int(minutes))


def test_deadlines_and_publication(monkeypatch):
    limits = functional_mode.settings({})
    assert limits["func_max_minutes"] == 90
    ist = functional_mode.IST
    with pytest.raises(ValueError, match="17:00"):
        functional_mode.usable_seconds(90, datetime(2026, 12, 14, 17, tzinfo=ist))
    assert functional_mode.usable_seconds(120, datetime(2026, 12, 14, 16, 59, tzinfo=ist)) == 1815
    assert functional_mode.usable_seconds(1, datetime(2026, 12, 14, 11, tzinfo=ist)) == 15
    monkeypatch.setenv("FUNCTIONAL", "1")
    monkeypatch.setenv("OPS_PUBLISH", "1")
    assert not Notifications(Path(".")).publishing


@pytest.mark.parametrize("marker", ["directory", "manifest"])
def test_functional_artifacts_excluded_by_all_consumers(tmp_path, capsys, marker):
    root = tmp_path / ("functional-test" if marker == "directory" else "renamed-run")
    root.mkdir()
    if marker == "manifest":
        (root / "queue_manifest.json").write_text('{"settings":{"measurements_valid":false}}', encoding="utf-8")
    point = root / "points_p256_o64.csv"
    point.write_text("valid,prompt_len,max_tokens,req_per_s\ntrue,256,64,9\n", encoding="utf-8")
    log = root / "gateway.jsonl"
    log.write_text('{"trace_id":"demo"}\n', encoding="utf-8")
    assert publish(root) is False
    assert "cannot be published" in capsys.readouterr().err
    with pytest.raises(ValueError, match="cannot be reported"):
        build(root, tmp_path / "report")
    assert load_points(point) == []
    assert load_csv_rows(str(point)) == []
    with pytest.raises(ValueError, match="no sweep CSVs"):
        load_sweep(str(point))
    with pytest.raises(ValueError, match="no valid B200"):
        import_points([point], tmp_path / "converted")
    with pytest.raises(ValueError, match="cannot provide capacity"):
        read_capacity(point)
    with pytest.raises(ValueError, match="cannot be replayed"):
        list(read_jsonl(log))
    with pytest.raises(ValueError, match="cannot be used for signals"):
        read_rows(log)
    assert not (tmp_path / "report").exists()


def test_invalid_rows_are_excluded_even_when_copied_out(tmp_path):
    point = tmp_path / "points_p256_o64.csv"
    point.write_text("measurements_valid,valid,prompt_len,max_tokens,req_per_s\nfalse,true,256,64,9\n",
                     encoding="utf-8")
    assert load_csv_rows(str(point)) == load_points(point) == []
    with pytest.raises(ValueError, match="no sweep CSVs"):
        load_sweep(str(point))
    with pytest.raises(ValueError, match="no valid B200"):
        import_points([point], tmp_path / "converted")
    with pytest.raises(ValueError, match="no valid, positive"):
        read_capacity(point)


def test_published_consumers_ignore_invalid_rows(monkeypatch):
    invalid_and_valid = ("measurements_valid,valid,beyond_kv_capacity,req_per_s,concurrency\n"
                         "false,True,False,99,1\ntrue,True,False,3,2\n")
    def git(args, **kwargs):
        if args[1] == "rev-parse":
            return "deadbeef"
        if args[1] == "ls-tree":
            return "results/sweep/points_p256_o64.csv\n"
        return invalid_and_valid
    monkeypatch.setattr(subprocess, "check_output", git)
    assert make_rate_baseline.generate()["shapes"]["p256_o64"]["req_per_s"] == 3
    sweeps, _ = spatial.read_published("fixture")
    assert all([row["req_per_s"] for row in rows] == ["3"] for rows in sweeps.values())


def test_functional_startup_oom_records_evidence_without_retry(tmp_path, monkeypatch):
    manifest = night_queue.Manifest(tmp_path, functional_mode.JOBS, functional_mode.settings({}))
    manager = night_queue.SharedServer(manifest, 8000, "")
    launches = []
    def evidence(selector, query):
        if query.startswith("--query-compute-apps"):
            return "GPU-a0, 72, python, 80000\n", None
        return "GPU-a0, 80000, 80\n", None
    def spawn(command, *, env, stdout, **_):
        launches.append(env)
        stdout.write(b"CUDA out of memory\n")
        return SimpleNamespace(pid=123, poll=lambda: 1)
    monkeypatch.setattr(night_queue, "evidence_query", evidence)
    monkeypatch.setattr(night_queue, "process_start", lambda pid: None)
    monkeypatch.setattr(night_queue.subprocess, "Popen", spawn)
    assert night_queue.execute_queue(manifest, manager, dry=False) == 1
    assert len(launches) == 1 and launches[0]["GPU_UTIL"] == "0.45" and launches[0]["OPS_PUBLISH"] == "0"
    evidence_file, = tmp_path.glob("server/*/server_start_summary.json")
    payload = json.loads(evidence_file.read_text(encoding="utf-8"))
    assert payload["memory_failure_in_log"] is True
    assert payload["measurements_valid"] is False and payload["mode"] == "functional"
    assert "NEIGHBOUR_MEMORY" not in payload["reason"]
    assert "FAIL server-smoke" in (tmp_path / "FUNCTIONAL_REPORT.md").read_text(encoding="utf-8")


def test_functional_duckdb_join_and_parquet_round_trip(tmp_path):
    pytest.importorskip("duckdb")
    from b200.functional_checks import reconcile
    trace = "functional-replay-0"
    rows = [{"trace_id": trace, "recorded_at": 2}]
    (tmp_path / "requests.csv").write_text(f"trace_id,group,measurements_valid\n{trace},test,false\n",
                                           encoding="utf-8")
    gateway = {"trace_id": trace, "status": "ok", "group": "test", "ts_start": 1}
    (tmp_path / "gateway_requests.jsonl").write_text(json.dumps(gateway) + "\n", encoding="utf-8")
    assert reconcile(tmp_path, rows, 2, 3) == {"rows": 1, "joined": 1, "parquet": "requests.parquet"}
    with pytest.raises(ValueError, match="counts differ"):
        reconcile(tmp_path, rows, 2, 4)


@pytest.mark.skipif(sys.platform != "linux", reason="The shared server lifecycle uses Linux process identity")
def test_time_box_stops_owned_server(tmp_path, monkeypatch):
    # A CPU-only stand-in for the long-lived shell wrapper. Exercise the same
    # process identity check, signal and wait logic as the real queue.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        start = None
        for _ in range(20):
            start = night_queue.process_start(child.pid)
            if start:
                break
            sleep(0.05)
        assert start is not None
        manifest = night_queue.Manifest(tmp_path, functional_mode.JOBS, functional_mode.settings({}))
        manager = night_queue.SharedServer(manifest, 8000, "")
        manager.process = child
        manager.attempts.append({"directory": "server", "wrapper_pid": child.pid, "proc_start": start})
        manifest.stop_at = monotonic() - 1
        monkeypatch.setattr(manager, "acquire", manifest.tick)
        assert night_queue.execute_queue(manifest, manager, dry=False) == 130
        assert child.poll() is not None
        assert night_queue.process_start(child.pid) is None
        assert "measurements_valid: false" in (tmp_path / "FUNCTIONAL_REPORT.md").read_text(encoding="utf-8")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
