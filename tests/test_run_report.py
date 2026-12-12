import json

import pytest

from scripts.run_report import build


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_report_uses_only_run_evidence_quotes_caveats_and_draws_charts(tmp_path):
    root = tmp_path / "night-2026-12-12"
    write(root, "STATUS.md", "| Job | Status | Completed steps | Reason |\n"
          "|---|---|---:|---|\n| gateway | failed | 0 | OSError [Errno 98] \\| port busy |\n")
    write(root, "queue_manifest.json", {"settings": {"commit": "b447842", "dry_run": False}})
    write(root, "DGX_LOG.md", "2026-12-12 dry-run start at b447842 (unrelated)\n"
          "2026-12-12 REAL RUN start at b447842 (strict idle gate not met; fixes pending)\n")
    write(root, "crosscheck/report-01/comparison_summary.json", {"rows": [{"concurrency": 64,
          "ttft_p95_ms": {"ours": 3208, "vllm_bench_serve": 5303, "relative_limit": 0.15, "status": "FAIL"},
          "throughput_req_per_s": {"ours": 12.7, "vllm_bench_serve": 12.6, "relative_limit": 0.1, "status": "PASS"}}]})
    write(root, "gateway-controls/attempt/aa/acceptance.json", {
        "control": "aa", "verdict": "INCONCLUSIVE", "rows": [{"rate": 10, "verdict": "INCONCLUSIVE"}]})
    write(root, "repeats/points_p256_o64.csv", "prompt_len,max_tokens,concurrency,valid,"
          "ttft_p95_s_client,out_tok_per_s_client\n256,64,64,True,1,200\n"
          "256,64,64,True,3,300\n256,64,64,False,999,999\n")
    write(root, "openloop/p256_o64-q50/attempt-01/workload.json", {"rate": 12.5,
          "command": ["vllm", "--random-input-len", "256", "--random-output-len", "64"]})
    write(root, "openloop/p256_o64-q50/attempt-01/vllm.json", {"p95_ttft_ms": 200, "failed": 0})
    report = build(root, tmp_path / "result")
    text = report.read_text(encoding="utf-8")
    assert "strict idle gate not met; fixes pending" in text and "unrelated" not in text
    assert r"?OSError [Errno 98] \| port busy?" in text
    assert "| 3208 | 5303 | 15 | FAIL |" in text and "| 12.7 | 12.6 | 10 | PASS |" in text
    assert "| 256:64 | 64 | Client TTFT p95 (s) | 2 | 1 | 3 | 2 |" in text
    assert "| 256:64 | 12.5 | 200 |" in text
    assert "gateway-controls/attempt/aa/acceptance.json" in text.replace("\\", "/")
    assert "999" not in text
    for name in ("crosscheck.png", "repeats.png", "openloop.png"):
        assert (report.parent / name).read_bytes().startswith(b"\x89PNG")
    with pytest.raises(FileExistsError):
        build(root, tmp_path / "result")


def test_missing_artifacts_do_not_get_filled_from_a_plan(tmp_path):
    root = tmp_path / "night-fixture"
    write(root, "openloop/report-001/openloop_summary.json", {"steps": ["p256_o64-q80"]})
    report = build(root, tmp_path / "result")
    text = report.read_text(encoding="utf-8")
    assert "DGX_LOG evidence not available" in text
    assert "## Open-loop\n\nnot available" in text
    assert "openloop_summary.json" in text
    assert "q80" not in text and "256:64" not in text
