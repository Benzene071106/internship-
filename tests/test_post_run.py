import csv
import json
from pathlib import Path
import subprocess
import sys

import pytest

from b200.night_queue import Manifest, Queue, Step
from scripts.post_run import run
from twinpipe.contracts import GroupSummary, ScenarioResult, TrafficMeta, TrafficRequest
from twinpipe.measurements import excluded_path
from twinpipe.traffic import save_traffic


GROUP = "ChatGPT-API log"
SERVING = {"gpu_name": "B200", "model": "Qwen/Qwen3-32B-FP8", "vllm_version": "0.11.1",
           "flags": {}, "max_num_batched_tokens": 8192, "max_model_len": 4096,
           "gpu_memory_utilization": 0.85}


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def fixture_run(root, *, dry=False, functional=False, aggregate=False):
    root.mkdir()
    settings = {"commit": "6a6847d", "model": SERVING["model"], "force": "0", "dry_run": dry,
                "batch_tokens": "8192", "gpu_selector": "0", "port": 8000}
    if functional:
        settings.update(mode="functional", measurements_valid=False)
    manifest = Manifest(root, ("sweep",), settings)
    manifest.data["server_attempts"].append({"directory": "server/start-01-fixture", "status": "ready"})
    job = manifest.data["jobs"]["sweep"]
    job["status"] = "completed"
    steps = [Step((256, 64), level) for level in (1, 2, 3, 4)]
    for step in steps:
        directory = root / "sweep" / step.key / "attempt-01-fixture"
        directory.mkdir(parents=True)
        relative = directory.relative_to(root).as_posix()
        row = {"valid": "True", "errors": 0, "completed": 20, "stream": "True",
               "ttft_p50_s_client": 0.2 * step.level, "ttft_p95_s_client": 0.3 * step.level,
               "itl_p50_s_client": 0.01, "itl_p95_s_client": 0.02, "e2e_p50_s_client": 1,
               "out_tok_per_s_server": 64 * step.level, "req_per_s": step.level,
               "model": SERVING["model"], "prompt_len": 256, "max_tokens": 64,
               "concurrency": step.level, "beyond_kv_capacity": "False"}
        with (directory / "point.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=row)
            writer.writeheader()
            writer.writerow(row)
        job["steps"][step.key] = {"status": "completed", "attempts": [
            {"directory": relative, "status": "completed"}], "result": relative}
    if aggregate:
        Queue(manifest, None, dry).summarize_job("sweep", steps)
    manifest.save()
    write_json(root / "serving.json", SERVING)
    write_json(root / "preflight_change.json",
               {"shape": [256, 64], "concurrency": 2, "group": GROUP, "serving": SERVING})
    meta = TrafficMeta(name="fixture", duration_s=1, source="synthetic" if dry or functional else "imported",
                       n_requests=2)
    requests = [TrafficRequest(req_id=str(i), ts=i * 0.1, tenant=GROUP, workload="",
                               prompt_tokens=256, max_tokens=64) for i in range(2)]
    save_traffic(root / "traffic.jsonl", meta, requests)
    (root / "measured").mkdir()
    measured = ScenarioResult(kind="measured", policy="baseline", traffic=meta.name, groups=[
        GroupSummary(group=f"{GROUP}/", n=2, ok_rate=1, ttft_p50_s=0.2, ttft_p95_s=0.3,
                     gateway_wait_p95_s=0.0, e2e_p95_s=1.0, finish_t_s=1.1)])
    (root / "measured/baseline.json").write_text(measured.model_dump_json(), encoding="utf-8")
    return root


@pytest.mark.parametrize(("name", "settings"), [
    ("night-6a6847d-dry-run", {"dry": True}),
    ("functional-demo", {"functional": True}),
    ("renamed-functional", {"functional": True}),
])
def test_requires_rehearsal_for_dry_or_excluded_runs(tmp_path, name, settings):
    root = fixture_run(tmp_path / name, **settings)
    out = tmp_path / "results"
    with pytest.raises(ValueError, match="requires --rehearsal"):
        run(root, out)
    assert not out.exists()


@pytest.mark.parametrize("aggregate", [True, False])
def test_full_chain_uses_queue_sweep_and_new_mechanism(tmp_path, aggregate):
    root = fixture_run(tmp_path / "night-6a6847d", aggregate=aggregate)
    out = tmp_path / "results"
    if aggregate:
        script = Path(__file__).resolve().parents[1] / "scripts/post_run.py"
        result = subprocess.run([sys.executable, str(script), str(root), "--out", str(out)],
                                text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        run(root, out)
    mechanism = json.loads((out / "f1/mechanism.json").read_text(encoding="utf-8"))
    validation = json.loads((out / "f1/validation_baseline.json").read_text(encoding="utf-8"))
    preflight = json.loads((out / "f2.json").read_text(encoding="utf-8"))
    attribution = json.loads((out / "f3.json").read_text(encoding="utf-8"))
    provenance = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
    assert validation["checks"]
    assert mechanism["mechanism_id"] == validation["mechanism_id"] == preflight["fit_mechanism_id"]
    assert mechanism["mechanism_id"] == attribution["mechanism_id"]
    assert preflight["prediction"]["ttft_p95_s"] == pytest.approx(0.6)
    assert preflight["verdict"] == "UNKNOWN" and preflight["prediction"]["ttft_upper_s"] is None
    assert attribution["status"] == "MODELED"
    assert len(provenance["sweep_points"]) == (1 if aggregate else 4)
    assert (out / f"queue/{root.name}/report.md").is_file()


@pytest.mark.parametrize("functional", [True, False])
def test_rehearsal_marks_all_files_and_markdown_headings(tmp_path, functional):
    root = fixture_run(tmp_path / ("functional-fixture" if functional else "night-6a6847d-dry-run"),
                       dry=not functional, functional=functional)
    out = run(root, tmp_path / "results", rehearsal=True)
    files = [p for p in out.rglob("*") if p.is_file()]
    assert files and all(path.name.startswith("REHEARSAL-") and excluded_path(path) for path in files)
    report, = out.rglob("REHEARSAL-report.md")
    text = report.read_text(encoding="utf-8")
    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert headings and all("REHEARSAL" in line for line in headings)
    assert "(REHEARSAL-crosscheck.png)" in text
    assert (report.parent / "REHEARSAL-crosscheck.png").read_bytes().startswith(b"\x89PNG")


@pytest.mark.parametrize("missing", ["measured/baseline.json", "traffic.jsonl", "preflight_change.json"])
def test_names_missing_inputs(tmp_path, missing):
    root = fixture_run(tmp_path / "night-fixture")
    (root / Path(missing)).unlink()
    out = tmp_path / "results"
    with pytest.raises(ValueError, match=missing):
        run(root, out)
    assert not out.exists()



def test_missing_completed_sweep_is_not_replaced_with_other_steps(tmp_path):
    root = fixture_run(tmp_path / "night-fixture")
    path = root / "queue_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["jobs"]["repeats"] = manifest["jobs"].pop("sweep")
    manifest["job_order"] = ["repeats"]
    write_json(path, manifest)
    out = tmp_path / "results"
    with pytest.raises(ValueError, match="completed sweep job"):
        run(root, out)
    assert not out.exists()
