import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from b200 import f1_clean_sweep as job


def test_tier_a_schedule_preserves_seed_order_capacity_and_time():
    result = job.schedule(477_504, "A")
    assert len(result) == 30 and len({row.key for row in result}) == 30
    assert all(c.seed == 7 for c in result[:15]) and all(c.seed == 19 for c in result[15:])
    assert [(c.shape, c.concurrency) for c in result[:15]] == [
        (shape, level) for shape, levels in zip(job.NEW, [
            (497, 746, 995, 1492, 1990), (219, 329, 439, 658, 878), (129, 193, 257, 386, 515),
        ]) for level in levels
    ]
    assert [(c.shape, c.concurrency) for c in result[15:]] == [
        (c.shape, c.concurrency) for c in result[:15][::-1]
    ]
    assert len(result) * (job.WARMUP + job.MEASUREMENT) == 8100


def test_optional_grid_and_rejected_rounding():
    rows = job.schedule(477_504, "B")
    assert len(rows) == 75 and len({row.key for row in rows}) == 75
    assert {c.seed for c in rows if c.shape in job.NEW} == {43}
    assert rows == job.schedule(477_504, "B")
    with pytest.raises(ValueError, match="rounding collapses"):
        job.schedule(10, "A")


@pytest.mark.parametrize(("valid", "peak", "exit_code"), [(True, 5.0, 0), (False, 0.0, 2), (False, 5.1, 2)])
def test_per_cell_manifest_persists_paths_settings_and_failure(tmp_path, monkeypatch, valid, peak, exit_code):
    manifest = job.GridManifest(tmp_path, {"tier": "A"})
    cells = job.schedule(477_504, "A")
    cell = cells[0]
    manifest.plan(477_504, cells, 1990)
    ready = {"base": "http://127.0.0.1:8000", "pid": 123, "log": "startup.log", "gpu_index": "0"}
    waits = []
    def drained(*_):
        waits.append(True)
        return True

    def fake_child(command, env, log, *_):
        path = Path(command[command.index("--out") + 1])
        salt = command[command.index("--cache-salt") + 1]
        fields = dict(prefix_cache_hit_peak_pct=peak, cache_salt=salt, seed=7, prompt_len=384, max_tokens=96, concurrency=497, valid=valid,
                      invalid_reason="" if valid else "synthetic issue", drained=True,
                      ttft_p95_s_client=2.0, ttft_samples_client=200)
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(fields))
            writer.writeheader()
            writer.writerow(fields)
        Path(job.request_csv(str(path))).write_text("sample\n", encoding="utf-8")
        log.write_text("fixture\n", encoding="utf-8")
        return exit_code

    monkeypatch.setattr(job, "wait_idle", drained)
    monkeypatch.setattr(job, "run_child", fake_child)
    if valid:
        job.collect_cell(manifest, SimpleNamespace(), ready, cell)
    else:
        with pytest.raises(ValueError, match="prefix cache reuse" if peak > 5 else "invalid cell"):
            job.collect_cell(manifest, SimpleNamespace(), ready, cell)
    data = json.loads((tmp_path / "f1_grid_manifest.json").read_text())
    note = data["cells"][cell.key]
    assert note["status"] == ("invalid" if peak > 5 else "complete" if valid else "incomplete")
    assert note["prefix_cache_hit_peak_pct"] == peak
    assert note["cache_salt"] == note["command"][note["command"].index("--cache-salt") + 1]
    assert note["summary"].endswith("point_summary.json")
    if peak > 5:
        assert note["reason"] == "prefix cache reuse"
    assert note["drained_before"] and note["drained_after"] and len(waits) == 2
    assert "--stream" in note["command"] and note["command"][note["command"].index("--seed")+1] == "7"
    assert (tmp_path / note["requests"]).is_file()
    assert data["cells"][cells[1].key]["status"] == "pending"
    assert data["status"] == "INCOMPLETE"


def test_small_server_limit_keeps_the_entire_plan_and_collects_nothing(tmp_path):
    manifest = job.GridManifest(tmp_path, {"tier": "A"})
    with pytest.raises(ValueError, match="needs max_num_seqs=1990"):
        manifest.plan(477_504, job.schedule(477_504, "A"), 512)
    saved = json.loads((tmp_path / "f1_grid_manifest.json").read_text())
    assert saved["kv_cache_tokens"] == 477_504 and saved["required_max_seqs"] == 1990
    assert len(saved["cells"]) == 30 and all(row["status"] == "pending" for row in saved["cells"].values())


def test_clean_preflight_accepts_boundary_and_rejects_busy_samples(monkeypatch):
    delays = []
    monkeypatch.setattr(job, "sleep", delays.append)
    sample = {"memory_mib": 954, "util_pct": 4}
    manifest = SimpleNamespace(sample=lambda: sample)
    job.require_idle(manifest)
    assert delays == [5, 5]
    for memory, util in ((955, 4), (954, 5)):
        sample.update(memory_mib=memory, util_pct=util)
        with pytest.raises(ValueError, match="clean idle gate"):
            job.require_idle(manifest)


def test_clean_server_passes_its_own_sequence_limit(tmp_path, monkeypatch):
    manifest = job.GridManifest(tmp_path, {"max_num_seqs": 1990, "gpu_index": 0})
    manager = job.CleanServer(manifest, 8000, "8192")
    def fake_popen(command, *, env, **kwargs):
        assert command == ["bash", "b200/full_sweep.sh"]
        assert env["MAX_SEQS"] == "1990" and env["MAX_BATCHED_TOKENS"] == "8192"
        assert "FORCE" not in env and env["QUEUE_SERVER_ONLY"] == "1"
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(job.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(job, "process_start", lambda pid: "fixture")
    monkeypatch.setattr(manager, "wait_ready", lambda attempt: {"ready": True})
    assert manager.start() == {"ready": True}
    assert manifest.data["server_attempts"][0]["wrapper_pid"] == 123


@pytest.mark.parametrize("tier", ("A", "B"))
def test_each_planned_cell_commands_a_distinct_run_scoped_salt(tmp_path, tier):
    server = {"base": "http://127.0.0.1:8000", "pid": 123, "log": "fixture.log"}
    cells = job.schedule(477_504, tier)
    salts = set()
    for run in ("a", "b"):
        for cell in cells:
            argv = job.command_for(cell, server, tmp_path / run / cell.key / "point.csv")
            salt = argv[argv.index("--cache-salt") + 1]
            assert cell.key in salt
            salts.add(salt)
    assert len(salts) == 2 * len(cells)


def test_slow_vllm_shutdown_escalates_and_run_still_reaches_complete(tmp_path, monkeypatch):
    """Both 18 Dec attempts crashed in stop(): the launcher outlived SIGTERM, and COMPLETE was never written."""
    sent = []
    alive = {"up": True}
    monkeypatch.setattr(job.sys, "platform", "linux")
    # Windows CI has no signal.SIGKILL; the sweep itself only runs on Linux.
    monkeypatch.setattr(job, "signal", SimpleNamespace(
        SIGTERM=SimpleNamespace(name="SIGTERM"), SIGKILL=SimpleNamespace(name="SIGKILL")))
    monkeypatch.setattr(job, "git_preflight", lambda *a: ("c" * 40, None))
    monkeypatch.setattr(job, "gpu_plane", lambda index: ("GPU-x", 900, 0))
    monkeypatch.setattr(job, "require_idle", lambda manifest: None)
    monkeypatch.setattr(job, "parse_kv_cache_tokens", lambda log: 443536)
    monkeypatch.setattr(job, "sleep", lambda s: None)
    monkeypatch.setattr(job, "SHUTDOWN_WAIT", 0, raising=False)
    monkeypatch.setattr(job.CleanServer, "start", lambda self: self.attempts.append(
        {"directory": "server", "wrapper_pid": 4242}) or {"log": "x", "gpu_index": "0"})
    monkeypatch.setattr(job.CleanServer, "owned", lambda self, attempt: alive["up"])
    monkeypatch.setattr(job.CleanServer, "stop_functional_worker", lambda self, attempt: sent.append("worker"))

    def fake_kill(pid, sig):
        sent.append(sig.name)
        if sig == job.signal.SIGKILL:
            alive["up"] = False

    monkeypatch.setattr(job.os, "kill", fake_kill)
    monkeypatch.setattr(job, "collect_cell", lambda manifest, manager, server, cell: manifest.record(cell, status="complete"))
    monkeypatch.setattr(job.GridManifest, "sample", lambda self: None)
    args = SimpleNamespace(tier="A", out=tmp_path / "out", gpu_index=0, allocation="x", max_seqs=2048, port=8000, f3_floods=[], mech=False, fill=None, max_cells=None)
    job.collect(args)
    data = json.loads((tmp_path / "out" / "f1_grid_manifest.json").read_text())
    assert sent == ["SIGTERM", "worker", "SIGKILL"]
    assert data["status"] == "COMPLETE" and len(data["cells"]) == 30
    assert all(row["status"] == "complete" for row in data["cells"].values())


def test_tier_c_uses_only_unseen_shapes_one_seed_and_fits_the_cap():
    rows = job.schedule(443_536, "C")
    assert len(rows) == 25 and len({r.key for r in rows}) == 25
    assert {r.shape for r in rows} == set(job.FRESH)
    assert not set(job.FRESH) & {*job.NEW, *job.ANCHORS}
    assert {r.seed for r in rows} == {job.FRESH_SEED}
    assert max(r.concurrency for r in rows) <= 2048
    assert rows == job.schedule(443_536, "C")


def test_f3_phase_failure_is_recorded_and_not_raised(tmp_path, monkeypatch):
    manifest = job.GridManifest(tmp_path, {"tier": "C"})
    monkeypatch.setattr(job, "wait_idle", lambda *_: False)
    job.f3_phase(manifest, None, {"base": "http://127.0.0.1:8000"}, [150])
    assert manifest.data["f3"]["status"] == "failed" and "drain" in manifest.data["f3"]["reason"]


def test_f3_phase_runs_command_on_the_running_server(tmp_path, monkeypatch):
    manifest = job.GridManifest(tmp_path, {"tier": "C"})
    monkeypatch.setattr(job, "wait_idle", lambda *_: True)
    seen = {}

    class Child:
        returncode = 0
        def poll(self):
            return 0

    def popen(command, **kw):
        seen["command"] = command
        out = Path(command[command.index("--out") + 1])
        out.mkdir()
        (out / "coalitions.json").write_text("{}", encoding="utf-8")
        return Child()

    monkeypatch.setattr(job.subprocess, "Popen", popen)
    job.f3_phase(manifest, None, {"base": "http://127.0.0.1:8000"}, [150, 350])
    assert manifest.data["f3"]["status"] == "complete"
    assert seen["command"][seen["command"].index("--upstream") + 1] == "http://127.0.0.1:8000"
    assert seen["command"][seen["command"].index("--floods") + 1:seen["command"].index("--floods") + 3] == ["150", "350"]


def test_shared_gate_wants_the_agreed_memory_and_nobody_computing(monkeypatch):
    monkeypatch.setattr(job, "sleep", lambda _: None)
    sample = {}
    manifest = SimpleNamespace(sample=lambda: sample)
    monkeypatch.setenv("SHARED_BASELINE_MIB", "15324")
    for memory, util, starts in ((15324, 0, True), (15724, 4, True), (15725, 0, False), (14923, 0, False), (936, 0, False), (15324, 5, False)):
        sample.update(memory_mib=memory, util_pct=util)
        if starts:
            job.require_idle(manifest)
        else:
            with pytest.raises(ValueError, match="gate failed"):
                job.require_idle(manifest)
    for wrong in ("954", "24577", "15k", "-1"):
        monkeypatch.setenv("SHARED_BASELINE_MIB", wrong)
        with pytest.raises(ValueError):
            job.require_idle(manifest)


def test_a_sweep_goes_on_and_notes_when_someone_else_computed(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "sleep", lambda _: None)
    manifest = job.GridManifest(tmp_path, {})
    use = iter((0, 4, 0, 60))
    monkeypatch.setattr(manifest, "sample", lambda: {"ts": "t", "cell": "c", "util_pct": next(use)})
    job.look_for_others(manifest)
    assert "others_computed" not in json.loads((tmp_path / "f1_grid_manifest.json").read_text())
    job.look_for_others(manifest)
    assert json.loads((tmp_path / "f1_grid_manifest.json").read_text())["others_computed"] == [{"ts": "t", "cell": "c", "util_pct": 60}]
