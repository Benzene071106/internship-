import json
import os
import signal
import subprocess
import sys
import time

import pytest

from b200 import f1_clean_sweep as job
from scripts import phase2_interference as inter, phase2_score as score, stall_probe as probe

TOKENS = 443_536


def cells():
    out = []
    for c in job.schedule(TOKENS, "D"):
        kind = "control" if (c.shape, c.ratio) in {(s, float(r)) for s, r in job.CONTROLS} else "ood"
        out.append({"shape": list(c.shape), "c": c.concurrency, "ratio": c.ratio, "kind": kind})
    return out


def test_tier_d_plan_is_fixed_fits_the_server_and_has_no_historical_ood():
    plan = job.schedule(TOKENS, "D")
    assert len(plan) == 10 and len({c.key for c in plan}) == 10 and {c.seed for c in plan} == {47}
    assert plan == job.schedule(TOKENS, "D")
    assert max(c.concurrency for c in plan) <= 2048
    assert all(sum(c.shape) <= 4096 for c in plan)  # MAX_LEN of the launcher
    ood = [c for c in plan if (c.shape, c.ratio) not in {(s, float(r)) for s, r in job.CONTROLS}]
    assert len(ood) == 8
    shapes = {c.shape for c in ood if c.ratio == 1.0}
    assert all(p > 2048 or p < 256 or o > 640 for p, o in shapes)


def test_refusal_uses_the_real_lock_and_refuses_all_ood_and_keeps_controls():
    from twin import f1_nested as nested
    from twinloop import f2_preflight
    lock = json.loads(nested.LOCK.read_text(encoding="utf-8"))
    result = score.refusal(cells(), f2_preflight.load_predictor(lock))
    assert result["verdict"] == "PASS", result
    assert result["ood_refused"] == 8 and result["controls_in_region"] == 2


def test_refusal_fails_if_a_control_is_refused_or_ood_is_not():
    class Always:
        def __init__(self, inside):
            self.in_distribution = inside
    assert score.refusal(cells(), lambda s, c: Always(True))["verdict"] == "FAIL"
    assert score.refusal(cells(), lambda s, c: Always(False))["verdict"] == "FAIL"


def row(level, ttft, itl, valid="True"):
    return {"aggressor_concurrency": level, "victim": {"ttft_p95_s_client": ttft, "itl_p95_s_client": itl, "valid": valid}}


def test_interference_supported_flat_and_inconclusive():
    up = [row(0, 0.5, 0.020), row(4, 0.6, 0.024), row(16, 0.9, 0.030), row(64, 1.5, 0.045)]
    assert score.interference(up)["verdict"] == "SUPPORTED"
    flat = [row(0, 0.5, 0.020), row(4, 0.5, 0.020), row(16, 0.5, 0.021), row(64, 0.5, 0.021)]
    assert score.interference(flat)["verdict"] == "NOT_SUPPORTED"
    down = [row(0, 0.5, 0.020), row(4, 0.6, 0.030), row(16, 0.9, 0.018), row(64, 1.5, 0.045)]
    assert score.interference(down)["verdict"] == "NOT_SUPPORTED"
    assert score.interference(up[:2])["verdict"] == "INCONCLUSIVE"
    assert score.interference([row(0, 0.5, 0.02, "False")] + up[1:3])["verdict"] == "INCONCLUSIVE"


def test_detector_flags_a_long_silence_and_not_steady_chunks():
    steady = [i * 0.05 for i in range(2000)]
    assert probe.detect(steady, (0, 99))[0] is False
    gapped = [t for t in steady if not 30 <= t <= 50]
    flagged, longest = probe.detect(gapped, (0, 99))
    assert flagged and longest > 19
    assert probe.detect(gapped, (0, 25))[0] is False


def test_stall_scoring_needs_all_three_stalls_and_a_clean_control():
    good = {"stalls": [{"flagged": True}] * 3, "control": {"flagged": False}}
    assert score.stall(good)["verdict"] == "PASS"
    assert score.stall({**good, "control": {"flagged": True}})["verdict"] == "FAIL"
    assert score.stall({"stalls": [{"flagged": True}] * 2, "control": {"flagged": False}})["verdict"] == "FAIL"


@pytest.mark.skipif(sys.platform != "linux", reason="SIGSTOP and /proc exist only on the Linux serving host")
def test_resume_handler_continues_a_stopped_process():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        os.kill(child.pid, signal.SIGSTOP)
        probe.STOPPED.add(child.pid)
        with pytest.raises(SystemExit):
            probe.resume()
        time.sleep(0.2)
        with open(f"/proc/{child.pid}/stat") as handle:
            assert handle.read().split(") ")[1][0] != "T"
    finally:
        child.kill()
        child.wait()


def test_interference_command_has_distinct_salts_seeds_and_the_server_pid():
    args = type("A", (), {"base": "http://x", "model": "m", "pid": 7, "log": "l"})()
    from pathlib import Path
    a = inter.command(args, 128, 512, 32, 47, Path("/tmp/a0/victim.csv"))
    b = inter.command(args, 2048, 16, 16, 48, Path("/tmp/a16/aggressor.csv"))
    assert a[a.index("--seed") + 1] != b[b.index("--seed") + 1]
    assert a[a.index("--cache-salt") + 1] != b[b.index("--cache-salt") + 1]
    assert "--stream" in a and a[a.index("--vllm-pid") + 1] == "7"


def test_mech_phases_run_both_helpers_with_the_server_pid_and_record_failures(tmp_path, monkeypatch):
    from pathlib import Path
    manifest = job.GridManifest(tmp_path, {"tier": "D"})
    monkeypatch.setattr(job, "wait_idle", lambda *_: True)
    seen = []

    class Child:
        returncode = 0
        def poll(self):
            return 0

    def popen(command, **kw):
        seen.append(command)
        out = Path(command[command.index("--out") + 1])
        out.mkdir()
        (out / ("interference.json" if "phase2_interference" in command[1] else "stall.json")).write_text("{}")
        return Child()

    monkeypatch.setattr(job.subprocess, "Popen", popen)
    server = {"base": "http://127.0.0.1:8000", "pid": 4242, "log": "vllm.log"}
    job.mech_phases(manifest, None, server)
    assert manifest.data["interference"]["status"] == "complete" and manifest.data["stall"]["status"] == "complete"
    assert all(c[c.index("--pid") + 1] == "4242" for c in seen) and len(seen) == 2
    monkeypatch.setattr(job, "wait_idle", lambda *_: False)
    manifest2 = job.GridManifest(tmp_path / "b", {"tier": "D"}) if (tmp_path / "b").mkdir() is None else None
    job.mech_phases(manifest2, None, server)
    assert manifest2.data["stall"]["status"] == "failed"


def fake_sweep(tmp_path, ttft=2.0):
    """A synthetic tier D result directory shaped like a real one, to run the scorer end to end."""
    import csv
    plan = job.schedule(TOKENS, "D")
    manifest = job.GridManifest(tmp_path, {"tier": "D"})
    manifest.plan(TOKENS, plan, 2048)
    for c in plan:
        folder = tmp_path / "cells" / c.key
        folder.mkdir(parents=True)
        with (folder / "point.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, ["ttft_p95_s_client"])
            writer.writeheader()
            writer.writerow({"ttft_p95_s_client": ttft})
        manifest.record(c, status="complete", point=f"cells/{c.key}/point.csv")
    manifest.data["status"] = "COMPLETE"
    manifest.save()
    (tmp_path / "interference").mkdir()
    levels = [row(0, 0.5, 0.020), row(4, 0.6, 0.024), row(16, 0.9, 0.030), row(64, 1.5, 0.045)]
    (tmp_path / "interference" / "interference.json").write_text(json.dumps({"levels": levels}))
    (tmp_path / "stall").mkdir()
    (tmp_path / "stall" / "stall.json").write_text(json.dumps(
        {"stalls": [{"flagged": True}] * 3, "control": {"flagged": False}}))
    return tmp_path


def test_scorer_runs_end_to_end_on_a_synthetic_sweep_and_reports_everything(tmp_path, capsys):
    sweep = fake_sweep(tmp_path)
    out = tmp_path / "score.json"
    assert score.main([str(sweep), "--json-out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["j1a_refusal"]["verdict"] == "PASS" and len(data["j1a_refusal"]["justification"]) == 10
    assert data["j1b_interference"]["verdict"] == "SUPPORTED" and data["j2_stall"]["verdict"] == "PASS"
    printed = capsys.readouterr().out
    assert "J1a refusal: PASS" in printed and "J2 stall: PASS" in printed


def test_scorer_survives_an_incomplete_cell_and_missing_helper_outputs(tmp_path):
    sweep = fake_sweep(tmp_path)
    manifest = json.loads((sweep / "f1_grid_manifest.json").read_text())
    key = next(iter(manifest["cells"]))
    manifest["cells"][key]["status"] = "incomplete"
    (sweep / "f1_grid_manifest.json").write_text(json.dumps(manifest))
    (sweep / "interference" / "interference.json").unlink()
    (sweep / "stall" / "stall.json").unlink()
    out = sweep / "score.json"
    assert score.main([str(sweep), "--json-out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["j1a_refusal"]["verdict"] == "PASS" and "j2_stall" not in data
    unmeasured = [r for r in data["j1a_refusal"]["justification"] if r["actual_p95_s"] is None]
    assert len(unmeasured) == 1 and unmeasured[0]["refusal_justified"] is None
