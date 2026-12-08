import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from b200 import night_queue as night


def test_requested_order_and_dry_run_measure_one_level_for_each_job(capsys):
    jobs = night.read_jobs(night.ROOT / "b200/queues/tonight.txt")
    assert jobs == ("sweep", "gateway", "crosscheck", "repeats", "openloop")
    assert [len(night.steps_for(job)) for job in jobs] == [32, 6, 2, 36, 12]
    assert [len(night.steps_for(job, True)) for job in jobs] == [1, 2, 1, 1, 1]
    for job in jobs:
        dry = night.steps_for(job, True)
        assert all(step.shape == (256, 64) and night.seconds_for(step, True) == 30 for step in dry)
    assert [step.arm for step in night.steps_for("gateway")] == [
        "direct", "gateway", "gateway", "direct", "direct", "gateway",
    ]
    night.print_plan(jobs, True, "8192")
    plan = capsys.readouterr().out
    assert "DRY_RUN=1 plan | MAX_BATCHED_TOKENS=8192" in plan
    assert "Planned total: 0h 03m 04s plus server startup and drains." in plan


def test_failed_job_continues_and_resume_keeps_completed_artifacts(tmp_path, monkeypatch):
    jobs = ("sweep", "gateway", "openloop")
    settings = {"dry_run": True}
    manifest = night.Manifest(tmp_path, jobs, settings)
    manager = SimpleNamespace(acquire=lambda: {})
    executed = []
    fail_second = True

    def steps(job, dry):
        return {
            "sweep": [night.Step((256, 64), 16), night.Step((256, 64), 32)],
            "gateway": [night.Step((256, 64), 64, "direct")],
            "openloop": [night.Step((256, 64), percent=50)],
        }[job]

    def attempt(self, job, step, server, directory):
        header = (tmp_path / "STATUS.md").read_text(encoding="utf-8").splitlines()[:7]
        assert "UTC |" in header[2] and "IST" in header[2]
        assert header[3] == f"Current job: {job}"
        assert "256:64" in header[4] and str(step.level or step.percent) in header[4]
        assert header[5].startswith("Jobs done/failed: ")
        assert header[6].startswith("ETA: ")
        executed.append((job, step.key))
        (directory / "data.txt").write_text("preserve", encoding="utf-8")
        if step.level == 32 and fail_second:
            raise RuntimeError("simulated failure")

    monkeypatch.setattr(night, "steps_for", steps)
    monkeypatch.setattr(night.Queue, "attempt_step", attempt)
    def summarize_job(self, job, steps):
        if job == "sweep":
            self.jobs[job]["summary"] = "sweep"
            (self.manifest.out / "sweep" / "points_p256_o64.csv").write_text(
                "valid,beyond_kv_capacity,req_per_s\nTrue,False,40\n", encoding="utf-8",
            )

    monkeypatch.setattr(night.Queue, "summarize_job", summarize_job)
    assert night.Queue(manifest, manager, True).run() == 1
    assert executed == [("sweep", "p256_o64-c16"), ("sweep", "p256_o64-c32"), ("gateway", "p256_o64-c64-direct")]
    assert manifest.data["jobs"]["openloop"]["status"] == "skipped"
    assert "simulated failure" in (tmp_path / "STATUS.md").read_text(encoding="utf-8")
    failed = manifest.data["jobs"]["sweep"]["steps"]["p256_o64-c32"]["attempts"][0]["directory"]

    fail_second = False
    executed.clear()
    resumed = night.Manifest(tmp_path, jobs, settings)
    assert night.Queue(resumed, manager, True).run() == 0
    assert executed == [("sweep", "p256_o64-c32"), ("openloop", "p256_o64-q50")]
    assert (tmp_path / failed / "data.txt").read_text(encoding="utf-8") == "preserve"
    saved = json.loads((tmp_path / "queue_manifest.json").read_text(encoding="utf-8"))
    attempts = saved["jobs"]["sweep"]["steps"]["p256_o64-c32"]["attempts"]
    assert [item["status"] for item in attempts] == ["failed", "completed"]
    assert attempts[0]["directory"] != attempts[1]["directory"]


def test_server_attempt_budget_marks_remaining_jobs_unstable(tmp_path):
    manifest = night.Manifest(tmp_path, ("sweep", "gateway", "openloop"), {})
    manifest.data["server_attempts"] = [{"status": "stopped"} for _ in range(3)]
    manager = night.SharedServer(manifest, 8000, "")
    with pytest.raises(night.ServerUnstable, match="server unstable"):
        manager.acquire()
    assert night.Queue(manifest, manager, True).run() == 1
    assert all(entry["status"] == "failed" and entry["reason"] == "server unstable"
               for entry in manifest.data["jobs"].values())
    assert len(manager.attempts) == 3


def test_poisson_uses_eligible_closed_loop_rate_and_no_concurrency_cap(tmp_path):
    path = tmp_path / "points.csv"
    path.write_text("valid,beyond_kv_capacity,req_per_s\n"
                    "True,False,40\nTrue,True,90\nFalse,False,100\n", encoding="utf-8")
    assert night.best_rate(path) == 40
    step = night.Step((2048, 512), percent=80)
    command = night.native_command(step, {"base": "http://127.0.0.1:8000"}, Path("."), 30, 32)
    assert command[:3] == ["vllm", "bench", "serve"]
    assert command[-4:] == ["--request-rate", "32", "--burstiness", "1"]
    assert "--max-concurrency" not in command
    assert command[command.index("--num-prompts") + 1] == "960"
