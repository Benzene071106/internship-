import json
from pathlib import Path

import pytest

from b200 import night_queue, queue_dependencies
from bench import guidellm_crosscheck as guide


def test_guidellm_report_and_all_three_pair_verdicts():
    fixture = Path(__file__).parent / "fixtures/guidellm_0_9_0.json"
    parsed = guide.parse_report(fixture)
    assert parsed == {"completed": 512, "failed": 0, "ttft_samples": 512,
                      "ttft_p95_ms": 105.0, "throughput_req_per_s": 22.0}
    ours = {"completed": 512, "failed": 0, "ttft_samples_client": 512, "ttft_p95_s_client": 0.1,
            "req_per_s": 21.0}
    native = {"completed": 512, "failed": 0, "p95_ttft_ms": 125.0, "request_throughput": 22.0}
    result = guide.comparison(ours, native, parsed, 512)
    assert result["verdict"] == "FAIL"
    assert result["failed_pairs"] == ["ours_vs_vllm_bench_serve", "vllm_bench_serve_vs_guidellm"]
    pair = result["pairs"]["ours_vs_guidellm"]
    assert pair["verdict"] == "PASS"
    assert pair["ttft_p95_ms"]["relative_limit"] == 0.15
    assert pair["throughput_req_per_s"]["relative_limit"] == 0.10
    native["p95_ttft_ms"] = 106.0
    assert guide.comparison(ours, native, parsed, 512)["verdict"] == "PASS"
    parsed["completed"] -= 1
    assert guide.comparison(ours, native, parsed, 512)["failed_pairs"] == [
        "ours_vs_guidellm", "vllm_bench_serve_vs_guidellm"]


def test_exact_corpus_and_dry_run_command(tmp_path):
    corpus = tmp_path / "original.jsonl"
    corpus.write_text('{"prompt":"line one\\nline two"}\n', encoding="utf-8")
    destination = tmp_path / "corpus.json"
    assert len(guide.build_corpus(corpus, destination, (256, 64), 1)) == 64
    row, = json.loads(destination.read_text(encoding="utf-8"))["data"]
    assert row == {"prompt": "line one\nline two", "prompt_tokens_count": 256, "output_tokens_count": 64}
    argv = guide.command("http://127.0.0.1:8000", "test", 64, 64, 512, tmp_path, True)
    backend = json.loads(argv[argv.index("--backend") + 1])
    assert backend["target"] == "http://127.0.0.1:8000"
    assert backend["extras"]["body"]["min_tokens"] == backend["extras"]["body"]["max_tokens"] == 64
    assert {"kind=concurrent,streams=64", "kind=max_requests,count=512", "kind=max_duration,seconds=30"} <= set(argv)


@pytest.mark.parametrize("enabled", [False, True])
def test_guide_off_by_default_and_offline_plan(monkeypatch, capsys, enabled):
    args = ["night_queue", "--plan"]
    if enabled:
        args += ["--jobs", "crosscheck", "guidellm-check"]
    monkeypatch.setattr(night_queue.sys, "argv", args)
    monkeypatch.setenv("DRY_RUN", "1")
    monkeypatch.setattr(night_queue, "dependency_preflight", lambda *_: pytest.fail("plan probed dependencies"))
    assert night_queue.main() == 0
    output = capsys.readouterr().out
    assert ("guidellm-check" in output) is enabled
    if enabled:
        assert "guidellm-check | 1 arm(s), 256:64, c=64, 30 s measurement" in output


@pytest.mark.parametrize(("dependency", "args", "error"), [
    ("pandas", ["crosscheck"], "missing dependency: pandas"),
    ("tokenizer", ["crosscheck"], "missing dependency: offline tokenizer"),
    ("venv", ["crosscheck", "guidellm-check"], "missing dependency: guidellm venv"),
])
def test_missing_dependency_refuses_before_start(monkeypatch, tmp_path, capsys, dependency, args, error):
    monkeypatch.setattr(queue_dependencies, "venv_bin", lambda: tmp_path / "absent")
    monkeypatch.setattr(queue_dependencies, "probe",
                        lambda _python, script, name: name != dependency and
                        not (dependency == "tokenizer" and script == queue_dependencies.TOKENIZER))
    monkeypatch.setattr(night_queue.sys, "argv", ["night_queue", "--jobs", *args])
    monkeypatch.setattr(night_queue.sys, "platform", "linux")
    monkeypatch.setattr(night_queue, "SharedServer", lambda *_: pytest.fail("server initialized"))
    monkeypatch.setattr(night_queue, "git_preflight", lambda *_: pytest.fail("Git preflight reached"))
    with pytest.raises(SystemExit, match="2"):
        night_queue.main()
    assert error in capsys.readouterr().err


def test_guide_requires_earlier_crosscheck():
    with pytest.raises(ValueError, match="requires crosscheck earlier"):
        night_queue.validate_jobs(["guidellm-check", "crosscheck"], "--jobs")


def test_guide_arm_reuses_matched_server_and_writes_three_pairs(tmp_path, monkeypatch):
    from hashlib import sha256
    import shutil
    from types import SimpleNamespace

    ours, native, output = (tmp_path / arm for arm in ("ours", "native", "guide"))
    for path in (ours, native, output):
        path.mkdir()
    source = b'{"prompt":"fixture"}\n' * 512
    (ours / "corpus.jsonl").write_bytes(source)
    digest = sha256(source).hexdigest()
    (ours / "client_summary.json").write_text(json.dumps({
        "completed": 512, "failed": 0, "ttft_samples_client": 512,
        "ttft_p95_s_client": 0.105, "req_per_s": 22, "corpus_sha256": digest}), encoding="utf-8")
    (native / "vllm.json").write_text(json.dumps({
        "completed": 512, "failed": 0, "p95_ttft_ms": 105,
        "request_throughput": 22, "corpus_sha256": digest}), encoding="utf-8")
    identity = {"ready_file": "/run/current", "pid": 1234}
    for path in (ours, native):
        (path / "server_summary.json").write_text(json.dumps(identity), encoding="utf-8")
    server = {**identity, "base": "http://127.0.0.1:8000", "attempt": {"pending_drain": False}}
    manifest = SimpleNamespace(data={"jobs": {}}, result_dir=lambda job, key: ours if key.endswith("ours") else native,
                               save=lambda: None)
    queue = night_queue.Queue(manifest, None, True)
    monkeypatch.setattr(night_queue, "wait_idle", lambda *_: True)

    def child(argv, env, log, manager, selected, timeout):
        assert selected is server
        assert selected["attempt"]["pending_drain"]
        assert "kind=max_duration,seconds=30" in argv
        assert env["HF_HUB_OFFLINE"] == "1"
        assert timeout == 90
        fixture = Path(__file__).parent / "fixtures/guidellm_0_9_0.json"
        shutil.copyfile(fixture, log.parent / "guidellm.json")
        return 0

    monkeypatch.setattr(night_queue, "run_child", child)
    step, = night_queue.steps_for("guidellm-check", True)
    with pytest.raises(RuntimeError, match="current vLLM server"):
        queue.guidellm_arm(step, {**server, "pid": 999}, output, {}, 30)
    queue.guidellm_arm(step, server, output, {}, 30)
    result = json.loads((output / "pair_summary.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "PASS"
    assert result["guidellm_version"] == "0.9.0"
    assert len(result["pairs"]) == 3 and result["corpus_sha256"] == digest
    assert not server["attempt"]["pending_drain"]
