import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from b200 import night_queue as night


def test_requested_order_and_dry_run_measure_one_level_for_each_job(capsys):
    jobs = night.read_jobs(night.ROOT / "b200/queues/tonight.txt")
    assert jobs == ("crosscheck", "openloop", "gateway-controls", "gateway", "controls-post", "repeats")
    assert [len(night.steps_for(job)) for job in jobs] == [2, 12, 1, 9, 1, 36]
    assert [len(night.steps_for(job, True)) for job in jobs] == [1, 1, 1, 5, 1, 1]
    for job in jobs:
        dry = night.steps_for(job, True)
        assert all(step.shape == (256, 64) and night.seconds_for(step, True) == (465 if job in night.CONTROL_JOBS else 30) for step in dry)
    prelude, *scored = night.steps_for("gateway")
    assert (prelude.arm, prelude.level, prelude.seconds) == ("warmup", 10, 30)
    assert [step.arm for step in scored] == ["direct_1", "gateway_1", "direct_2", "gateway_2"] * 2
    night.print_plan(jobs, False, "8192")
    plan = capsys.readouterr().out
    assert "| 3 | gateway-controls | 15 arm(s); A/A, delay10, and normal ABAB controls with 30 s discarded warmup each | 0h 31m 33s |" in plan
    night.print_plan(jobs, True, "8192")
    plan = capsys.readouterr().out
    assert "DRY_RUN=1 plan | MAX_BATCHED_TOKENS=8192" in plan
    assert "Planned total: 0h 19m 36s plus server startup and drains." in plan


def test_status_refreshes_during_active_step_without_publication(tmp_path, monkeypatch):
    now = 0
    start = night.datetime(2026, 12, 11, 12, tzinfo=night.timezone.utc)
    monkeypatch.setattr(night, "monotonic", lambda: now)
    monkeypatch.setattr(night, "stamp", lambda: (start + night.timedelta(seconds=now)).isoformat())
    manifest = night.Manifest(tmp_path, ("gateway-controls",), {"dry_run": True})
    step, = night.steps_for("gateway-controls", True)
    manifest.current = {"job": "gateway-controls", "key": step.key, "started_at": night.stamp()}
    manifest.save()
    status = tmp_path / "STATUS.md"
    initial = status.read_text(encoding="utf-8")
    now = 14
    manifest.tick()
    assert status.read_text(encoding="utf-8") == initial

    now = 15
    manifest.tick()
    refreshed = status.read_text(encoding="utf-8")
    assert "12:00:15 UTC | 2026-12-11 17:30:15 IST" in refreshed
    assert "Current job: gateway-controls" in refreshed
    assert "ETA: 0h 07m 30s" in refreshed
    assert json.loads(manifest.path.read_text(encoding="utf-8"))["current"] == manifest.current


def test_failed_job_continues_and_resume_keeps_completed_artifacts(tmp_path, monkeypatch):
    jobs = ("repeats", "gateway", "openloop")
    settings = {"dry_run": True}
    manifest = night.Manifest(tmp_path, jobs, settings)
    manager = SimpleNamespace(acquire=lambda: {})
    executed = []
    fail_second = True

    def steps(job, dry):
        return {
            "repeats": [night.Step((256, 64), 16), night.Step((256, 64), 32)],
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
        if job == "repeats":
            (directory / "point.csv").write_text(
                f"valid,beyond_kv_capacity,req_per_s\n{step.level == 32},False,40\n", encoding="utf-8")

    monkeypatch.setattr(night, "steps_for", steps)
    monkeypatch.setattr(night.Queue, "attempt_step", attempt)
    monkeypatch.setattr(night.Queue, "summarize_job", lambda *_: None)
    assert night.Queue(manifest, manager, True).run() == 1
    assert executed == [("repeats", "p256_o64-c16"), ("repeats", "p256_o64-c32"), ("gateway", "p256_o64-c64-direct"),
                        ("openloop", "p256_o64-q50")]
    assert manifest.data["jobs"]["openloop"]["status"] == "completed"
    assert "simulated failure" in (tmp_path / "STATUS.md").read_text(encoding="utf-8")
    failed = manifest.data["jobs"]["repeats"]["steps"]["p256_o64-c32"]["attempts"][0]["directory"]

    fail_second = False
    executed.clear()
    resumed = night.Manifest(tmp_path, jobs, settings)
    assert night.Queue(resumed, manager, True).run() == 0
    assert executed == [("repeats", "p256_o64-c32")]
    assert (tmp_path / failed / "data.txt").read_text(encoding="utf-8") == "preserve"
    saved = json.loads((tmp_path / "queue_manifest.json").read_text(encoding="utf-8"))
    attempts = saved["jobs"]["repeats"]["steps"]["p256_o64-c32"]["attempts"]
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


@pytest.mark.parametrize(("neighbour_mib", "runtime_error"), [(2048, False), (2049, False), (2049, True)])
def test_server_evidence_distinguishes_neighbour_memory_from_new_allocations(
        tmp_path, monkeypatch, neighbour_mib, runtime_error):
    manifest = night.Manifest(tmp_path, ("sweep",), {})
    manager = night.SharedServer(manifest, 8000, "")
    gpu = "GPU-abc"
    first_app = f"{gpu}, 99999, another-server, {neighbour_mib}\n"
    current_apps = first_app + f"{gpu}, 123, current-server, 140000\nGPU-other, 555, unrelated, 3000\n"
    samples = iter([first_app, current_apps, first_app])

    def nvidia_smi(args, **kwargs):
        assert args[:3] == ["nvidia-smi", "-i", gpu]
        assert kwargs["timeout"] == 5
        if args[3].startswith("--query-compute-apps="):
            stdout = next(samples)
        else:
            assert args[3] == "--query-gpu=uuid,memory.used,utilization.gpu"
            stdout = f"{gpu}, 144000, 23\n"
        return SimpleNamespace(stdout=stdout)

    child = SimpleNamespace(pid=123, returncode=None)
    child.poll = lambda: child.returncode

    def spawn(command, *, env, stdout, **_):
        directory = Path(env["OUT"])
        (directory / "vllm_fixture.log").write_text(
            "Recovered: out of memory\n" + "".join(f"line {n}\n" for n in range(45)), encoding="utf-8")
        stdout.write(b"launcher fixture\n")
        return child

    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", gpu)
    monkeypatch.setattr(night.subprocess, "run", nvidia_smi)
    monkeypatch.setattr(night.subprocess, "Popen", spawn)
    monkeypatch.setattr(night, "process_start", lambda pid: f"owned:{pid}")
    monkeypatch.setattr(manager, "ready", lambda attempt: {"pid": 321, "attempt": attempt})
    monkeypatch.setattr(night.os, "kill", lambda *_: pytest.fail("diagnostics must not signal any PID"))
    server = manager.acquire()
    attempt = server["attempt"]
    directory = tmp_path / attempt["directory"]
    started = json.loads((directory / "server_start_summary.json").read_text(encoding="utf-8"))
    assert started["gpu"] == {"uuid": gpu, "memory_used_mib": 144000, "utilization_pct": 23}
    assert started["compute_apps"]["raw"] == current_apps
    assert started["neighbour_memory_mib"] == neighbour_mib
    assert started["unattributed_memory_mib"] == 140000
    assert started["reason"] == attempt["start_reason"] == "READY"
    assert started["vllm_log"]["last_40_lines"] == [f"line {n}" for n in range(5, 45)]

    child.returncode = 1
    expected = "vLLM exited during the job"
    if runtime_error:
        with (directory / "vllm_fixture.log").open("a", encoding="utf-8") as stream:
            stream.write("torch.OutOfMemoryError: allocation failed\n")
        expected = "NEIGHBOUR_MEMORY"
    elif neighbour_mib > 2048:
        expected += f"; neighbour holds {neighbour_mib} MiB"
    with pytest.raises(night.ServerDown) as lost:
        manager.require_alive(server)
    assert str(lost.value) == expected
    stopped = json.loads((directory / "server_exit_summary.json").read_text(encoding="utf-8"))
    assert stopped["wrapper_exit_code"] == 1
    assert stopped["launcher_log"]["last_40_lines"] == ["launcher fixture"]
    assert stopped["neighbour_memory_mib"] == neighbour_mib


@pytest.mark.parametrize(("memory_log", "app_memory", "expected"), [
    (None, 950, "vLLM launcher exited before readiness (code 1); neighbour holds 2180 MiB"),
    ("launcher", 950, "NEIGHBOUR_MEMORY"),
    ("gate", 950, "NEIGHBOUR_MEMORY"),
    ("vllm", 950, "NEIGHBOUR_MEMORY"),
    ("vllm", 818, "vLLM launcher exited before readiness (code 1)"),
])
def test_neighbour_start_failure_survives_retry_limit(tmp_path, monkeypatch, memory_log, app_memory, expected):
    manifest = night.Manifest(tmp_path, ("sweep", "gateway"), {})
    manager = night.SharedServer(manifest, 8000, "")
    calls = []

    def nvidia_smi(args, **_):
        stdout = (f"GPU-fixture, 72, python, 1230\nGPU-fixture, 73, python, {app_memory}\n"
                  if args[3].startswith("--query-compute-apps=") else "GPU-fixture, 2400, 90\n")
        return SimpleNamespace(stdout=stdout)

    def spawn(command, *, env, stdout, **_):
        calls.append(Path(env["OUT"]))
        stdout.write(b"GPU still has 2400 MiB in use\n")
        if memory_log == "launcher":
            stdout.write(b"Free memory on device is less than the requested reservation\n")
        if memory_log == "gate":
            stdout.write(b"GPU still has 2400 MiB in use after 120 s (limit: 2048 MiB).\n")
        if memory_log == "vllm":
            (calls[-1] / "vllm_fixture.log").write_text(
                "CUDA out of memory\n" + "trace line\n" * 45, encoding="utf-8")
        return SimpleNamespace(pid=20 + len(calls), poll=lambda: 1)

    monkeypatch.setattr(night.subprocess, "run", nvidia_smi)
    monkeypatch.setattr(night.subprocess, "Popen", spawn)
    monkeypatch.setattr(night.os, "kill", lambda *_: pytest.fail("diagnostics must not signal any PID"))
    assert night.Queue(manifest, manager, True).run() == 1
    assert len(calls) == night.START_LIMIT
    for directory, attempt in zip(calls, manager.attempts, strict=True):
        assert (attempt["status"], attempt["reason"]) == ("failed", expected)
        saved = json.loads((directory / "server_start_summary.json").read_text(encoding="utf-8"))
        assert saved["reason"] == expected
        assert saved["detail"] == "vLLM launcher exited before readiness (code 1)"
        assert saved["neighbour_memory_mib"] == 1230 + app_memory
        assert saved["launcher_log"]["last_40_lines"][0] == "GPU still has 2400 MiB in use"
        if memory_log == "vllm":
            assert saved["vllm_log"]["last_40_lines"] == ["trace line"] * 40
            assert saved["vllm_log"]["memory_error_line"] == "CUDA out of memory"
    assert {job["reason"] for job in manifest.data["jobs"].values()} == {expected}
    assert expected in (tmp_path / "STATUS.md").read_text(encoding="utf-8")


def test_retry_does_not_blame_unreaped_allocation_from_prior_attempt(tmp_path, monkeypatch):
    manifest = night.Manifest(tmp_path, ("sweep",), {})
    manager = night.SharedServer(manifest, 8000, "")
    manifest.data["server_attempts"].append({
        "status": "failed", "unattributed_gpu_apps": [["GPU-fixture", 72, "python"]],
    })
    apps = "GPU-fixture, 72, python, 3000\n"

    def nvidia_smi(args, **_):
        stdout = apps if args[3].startswith("--query-compute-apps=") else "GPU-fixture, 3000, [N/A]\n"
        return SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(night.subprocess, "run", nvidia_smi)
    monkeypatch.setattr(night.subprocess, "Popen", lambda *_, **__: SimpleNamespace(pid=123, poll=lambda: 1))
    with pytest.raises(night.ServerUnstable, match="exited before readiness"):
        manager.acquire()
    attempt = manager.attempts[-1]
    path = tmp_path / attempt["directory"] / "server_start_summary.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["gpu"]["utilization_pct"] is None
    assert payload["neighbour_memory_mib"] == 0
    assert payload["unattributed_memory_mib"] == 3000


def test_launcher_spawn_failure_keeps_reason_when_nvidia_smi_times_out(tmp_path, monkeypatch):
    manifest = night.Manifest(tmp_path, ("sweep",), {})
    manager = night.SharedServer(manifest, 8000, "")

    def gpu_timeout(args, **kwargs):
        raise night.subprocess.TimeoutExpired(args, kwargs["timeout"])

    def spawn(*_, **__):
        raise FileNotFoundError("fixture launcher missing")

    monkeypatch.setattr(night.subprocess, "run", gpu_timeout)
    monkeypatch.setattr(night.subprocess, "Popen", spawn)
    with pytest.raises(night.ServerUnstable, match="fixture launcher missing"):
        manager.acquire()
    assert len(manager.attempts) == night.START_LIMIT
    for attempt in manager.attempts:
        path = tmp_path / attempt["directory"] / "server_start_summary.json"
        evidence = json.loads(path.read_text(encoding="utf-8"))
        assert evidence["gpu"] is None and evidence["neighbour_memory_mib"] is None
        assert "timed out" in evidence["compute_apps"]["error"]
        assert "fixture launcher missing" in evidence["reason"]


def test_poisson_uses_eligible_closed_loop_rate_and_no_concurrency_cap(tmp_path):
    step = night.Step((2048, 512), percent=80)
    command = night.native_command(step, {"base": "http://127.0.0.1:8000"}, Path("."), 30, 32, "arm-salt")
    assert command[:3] == ["vllm", "bench", "serve"]
    assert command[-4:] == ["--request-rate", "32", "--burstiness", "1"]
    assert "--max-concurrency" not in command
    assert json.loads(command[command.index("--extra-body") + 1]) == {"cache_salt": "arm-salt"}
    assert command[command.index("--num-prompts") + 1] == "960"

@pytest.mark.parametrize(("fetch_ok", "fresh_head", "dirty", "problem"), [
    (True, "abc", False, None),
    (True, "abc", True, "working tree is dirty"),
    (True, "def", False, "HEAD differs from origin/main"),
    (False, "abc", False, "could not fetch origin main"),
])
def test_git_preflight(monkeypatch, fetch_ok, fresh_head, dirty, problem):
    results = {("rev-parse", "HEAD"): "abc", ("rev-parse", "FETCH_HEAD"): fresh_head,
               ("status", "--porcelain", "--untracked-files=normal"): "?? untracked" if dirty else ""}
    calls = []
    def fetch(args, **kwargs):
        assert args == ["git", "fetch", "origin", "main"] and kwargs["timeout"] == 30
        calls.append(args)
        if not fetch_ok:
            raise night.subprocess.TimeoutExpired(args, 30)

    monkeypatch.setattr(night.subprocess, "run", fetch)
    monkeypatch.setattr(night.subprocess, "check_output", lambda args, **_: results[tuple(args[1:])])
    if problem:
        with pytest.raises(ValueError, match=problem):
            night.git_preflight(False)
    else:
        assert night.git_preflight(False) == ("abc", [])
    assert night.git_preflight(True) == ("abc", [problem] if problem else [])
    assert len(calls) == 2


def test_published_baseline_selects_highest_eligible_rate(monkeypatch):
    from b200 import make_rate_baseline

    paths = [f"results/sweep/points_p2048_o{output}.csv" for output in (64, 512)]
    def git(args, **kwargs):
        if args[1] == "rev-parse":
            return "results-sha"
        assert args[2].split(":")[0] in ("-r", "results-sha")
        if args[1] == "ls-tree":
            return "\n".join(paths)
        rate = 4.8 if args[2].endswith("_o64.csv") else 3.0
        return ("concurrency,window_s,valid,beyond_kv_capacity,req_per_s\n"
                "64,240,True,False,2.0\n"
                f"192,240,True,False,{rate}\n"
                "256,240,True,True,5.0\n"
                "384,240,False,False,6.0\n")
    monkeypatch.setattr(make_rate_baseline.subprocess, "check_output", git)
    actual = make_rate_baseline.generate()
    assert actual == {"source_commit": "results-sha", "shapes": {
        "p2048_o64": {"concurrency": 192, "req_per_s": 4.8},
        "p2048_o512": {"concurrency": 192, "req_per_s": 3.0},
    }}


@pytest.mark.parametrize("force", ["0", "1"])
def test_force_reaches_shared_launcher_and_controls(tmp_path, monkeypatch, force):
    manifest = night.Manifest(tmp_path, ("gateway-controls",), {"force": force, "commit": "abc"})
    manager = night.SharedServer(manifest, 8000, "")
    captured = []

    def popen(command, *, env, **kwargs):
        captured.append((command, env["FORCE"]))
        return SimpleNamespace(pid=123)

    server = {"gpu_index": "0", "ready_file": "fixture", "attempt": {"pending_drain": False}}
    monkeypatch.setattr(night.subprocess, "Popen", popen)
    monkeypatch.setattr(manager, "wait_ready", lambda _: server)
    monkeypatch.setattr(night, "compute_apps", lambda _: {"entries": []})
    def run_child(command, env, *_):
        assert (env["CONTROL_DURATION"], env["CONTROL_WARMUP"]) == ("120", "30")
        captured.append((command, env["FORCE"]))
        return 0

    monkeypatch.setattr(night, "run_child", run_child)
    monkeypatch.setattr(night, "wait_gateway_port", lambda _: None)
    monkeypatch.setattr(night, "wait_idle", lambda *_: True)
    assert manager.acquire() is server
    night.Queue(manifest, manager, False).attempt_step(
        "gateway-controls", night.steps_for("gateway-controls")[0], server, tmp_path)
    assert captured == [(["bash", "b200/full_sweep.sh"], force), (["bash", "b200/gateway_controls.sh"], force)]


def test_queue_signals_only_owned_gateway_groups(tmp_path, monkeypatch):
    records = tmp_path / "gateway" / "shape" / "attempt-01-fixture" / "gateway-processes"
    records.mkdir(parents=True)
    (records / "123").write_text("boot:owned", encoding="utf-8")
    (records / "234").write_text("boot:stale", encoding="utf-8")
    (records / "345").write_text("boot:not-leader", encoding="utf-8")
    identities = {123: "boot:owned", 234: "boot:reused", 345: "boot:not-leader"}
    monkeypatch.setattr(night, "process_start", identities.get)
    monkeypatch.setattr(night.os, "getpgid", lambda pid: 123 if pid == 123 else 42, raising=False)
    signaled = []
    monkeypatch.setattr(night.os, "killpg", lambda pid, sig: signaled.append((pid, sig)), raising=False)

    assert night.stop_previous_gateways(tmp_path) == [(123, "boot:owned")]
    assert signaled == [(123, night.signal.SIGTERM)]


@pytest.mark.parametrize("release_after", [3, None])
def test_gateway_port_wait_uses_bind_and_never_signals_unknown_listener(
    tmp_path, monkeypatch, release_after
):
    now = 0
    ticks = []
    manifest = SimpleNamespace(out=tmp_path, tick=lambda: ticks.append(now))
    monkeypatch.setattr(night, "monotonic", lambda: now)
    monkeypatch.setattr(night.os, "killpg", lambda *_: pytest.fail("unowned process signaled"), raising=False)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def sleep(seconds):
            nonlocal now
            now += seconds
            if now == release_after:
                listener.close()

        monkeypatch.setattr(night, "sleep", sleep)
        if release_after is None:
            with pytest.raises(RuntimeError, match=f"port {port} still in use by unknown process"):
                night.wait_gateway_port(manifest, port)
            assert now == 30
        else:
            night.wait_gateway_port(manifest, port)
            assert now == release_after

    assert len(ticks) == now


@pytest.mark.parametrize(("rate", "ttft", "n", "verdict"), [
    (10.9, 114, 200, "PASS"),
    (11.1, 114, 200, "FAIL"),
    (10.0, 116, 200, "FAIL"),
    (10.0, 116, 199, "INCONCLUSIVE"),
])
def test_crosscheck_scores_client_metrics(rate, ttft, n, verdict):
    point = dict(valid="True", invalid_reason="", req_per_s=str(rate),
                 ttft_p95_s_client=str(ttft / 1000), ttft_samples_client=str(n))
    native = dict(request_throughput=10, p95_ttft_ms=100, completed=200)
    result = night.crosscheck_metrics(point, native)
    assert result["verdict"] == verdict
    if n < 200:
        assert result["ttft_p95_ms"] == {"status": "low n"}
    assert night.crosscheck_metrics(dict(point, invalid_reason="not drained"), native)["verdict"] == "INCONCLUSIVE"


def test_repeats_excludes_invalid_trials_and_flags_instability():
    point = dict(valid="True", invalid_reason="", ttft_samples_client="199", ttft_p95_s_client="0.5")
    points = [dict(point, req_per_s=str(rate)) for rate in (9, 10, 11)]
    points.append(dict(point, invalid_reason="not drained", req_per_s="999"))
    metrics = night.repeat_metrics(points, ("req_per_s", "ttft_p95_s_client"))
    assert metrics["req_per_s"] == dict(median=10, min=9, max=11, eligible_trials=3,
                                         spread_ratio=0.2, status="unstable")
    assert metrics["ttft_p95_s_client"]["status"] == "low n"
    assert metrics["ttft_p95_s_client"]["median"] is None


@pytest.mark.parametrize(("pre", "post", "expected"), [
    ("completed", "completed", {"pre": True, "post": True}),
    ("failed", "completed", {"pre": False, "post": True}),
    ("completed", "failed", {"pre": True, "post": False}),
    ("skipped", "pending", {"pre": False, "post": False}),
])
def test_gateway_verdict_requires_completed_controls(tmp_path, monkeypatch, pre, post, expected):
    manifest = night.Manifest(tmp_path, ("gateway-controls", "gateway", "controls-post"), {"commit": "fixture"})
    manifest.data["jobs"]["gateway-controls"]["status"] = pre
    manifest.data["jobs"]["controls-post"]["status"] = post
    calls = []

    def report(*args, brackets):
        calls.append(brackets)
        return "PASS" if all(brackets.values()) else "INCONCLUSIVE"

    monkeypatch.setattr(night, "gateway_report", report)
    night.Queue(manifest, None, True).summarize_job("gateway", night.steps_for("gateway", True))
    assert calls == [expected]


def test_post_bracket_finishes_before_gateway_verdict(tmp_path, monkeypatch):
    jobs = ("gateway-controls", "gateway", "controls-post")
    manifest = night.Manifest(tmp_path, jobs, {"commit": "fixture"})
    queue = night.Queue(manifest, None, True)
    calls = []
    monkeypatch.setattr(queue, "run_step", lambda job, step: calls.append(job))

    def summarize(job, _):
        if job == "gateway":
            assert queue.jobs["controls-post"]["status"] == "completed"
            calls.append("gateway final verdict")

    monkeypatch.setattr(queue, "summarize_job", summarize)
    assert queue.run() == 0
    assert calls == ["gateway-controls", *(["gateway"] * 5), "controls-post", "gateway final verdict"]


@pytest.mark.parametrize("job", night.CONTROL_JOBS)
def test_control_cannot_retry_after_server_loss_or_queue_resume(tmp_path, monkeypatch, job):
    manifest = night.Manifest(tmp_path, (job,), {})
    acquisitions = []
    manager = SimpleNamespace(acquire=lambda: acquisitions.append(True))
    queue = night.Queue(manifest, manager, True)

    def crash(*args):
        raise night.ServerDown("fixture server lost")

    monkeypatch.setattr(queue, "attempt_step", crash)
    step, = night.steps_for(job, True)
    with pytest.raises(RuntimeError, match="fixture server lost"):
        queue.run_step(job, step)
    resumed = night.Queue(night.Manifest(tmp_path, (job,), {}), manager, True)
    with pytest.raises(RuntimeError, match="already attempted"):
        resumed.run_step(job, step)
    assert len(acquisitions) == 1
    assert len(resumed.jobs[job]["steps"][step.key]["attempts"]) == 1


def test_unrelated_launcher_failure_is_not_blamed_on_a_neighbour(tmp_path, monkeypatch):
    manifest = night.Manifest(tmp_path, ("sweep",), {})
    manager = night.SharedServer(manifest, 8000, "")

    def nvidia_smi(args, **_):
        stdout = ("GPU-fixture, 72, python, 3000\n" if args[3].startswith("--query-compute-apps=")
                  else "GPU-fixture, 3100, 0\n")
        return SimpleNamespace(stdout=stdout)

    def spawn(command, *, env, stdout, **_):
        stdout.write(b"ImportError: cannot import name fixture\n")
        return SimpleNamespace(pid=30, poll=lambda: 1)

    monkeypatch.setattr(night.subprocess, "run", nvidia_smi)
    monkeypatch.setattr(night.subprocess, "Popen", spawn)
    with pytest.raises(night.ServerUnstable) as caught:
        manager.acquire()
    assert "NEIGHBOUR_MEMORY" not in str(caught.value)
    assert "neighbour holds 3000 MiB" in str(caught.value)
    attempt = manager.attempts[-1]
    saved = json.loads((tmp_path / attempt["directory"] / "server_start_summary.json").read_text(encoding="utf-8"))
    assert saved["memory_failure_in_log"] is False and saved["neighbour_memory_mib"] == 3000
