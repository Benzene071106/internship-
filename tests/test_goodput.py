import json

import pytest

from eval.goodput import main, score, thresholds


GROUP = "ChatGPT-API log"
TARGETS = {GROUP: (1.5, 0.08)}


def test_goodput_counts_only_successful_start_cohort_meeting_both_slos(tmp_path):
    path = tmp_path / "case_requests.csv"
    path.write_text("concurrency,started_in_measurement_window,in_measurement_window,ok,ttft_s,itl_s\n"
                    "64,True,False,True,1.5,0.08\n"    # Valid start that completed after the window.
                    "64,False,True,True,0.1,0.01\n"    # Prior-window arrival.
                    "64,True,True,True,1.5,0.09\n"
                    "64,True,True,True,1.6,0.05\n"
                    "64,True,True,False,,\n"
                    "64,True,True,True,0.4,\n"
                    "128,True,True,True,0.4,0.02\n", encoding="utf-8")
    with pytest.raises(ValueError, match="multiple measurement"):
        score(path, TARGETS, 10, group=GROUP)
    report = score(path, TARGETS, 10, group=GROUP, concurrency=64)
    assert report["covered_group_goodput_req_per_s"] == 0.1 and report["complete_slo_coverage"]
    assert report["groups"][GROUP] == {
        "requests": 5, "qualified": 1, "failed": 1, "missing_latency": 1, "goodput_req_per_s": 0.1}


def test_legacy_start_times_and_unknown_group_report_partial(tmp_path):
    path = tmp_path / "case_requests.csv"
    path.write_text("group,started_s,ok,ttft_s,itl_s\n"
                    f"{GROUP},0,True,1,0.01\n"
                    "GPT-4-API log,9.5,True,1,0.01\n"
                    f"{GROUP},10,True,1,0.01\n", encoding="utf-8")
    report = score(path, TARGETS, 10)
    assert report["groups"]["GPT-4-API log"]["reason"] == "SLOs not yet defined"
    assert report["covered_group_goodput_req_per_s"] == 0.1 and not report["complete_slo_coverage"]


def test_cli_exits_with_explicit_missing_slo_status(tmp_path, monkeypatch, capsys):
    path = tmp_path / "slos.yaml"
    path.write_text("targets:\n  AIML/ai-tutor: {ttft_p95_s: 1.5}\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["goodput", "--slos", str(path), "--duration-s", "10",
                                    "--requests", str(tmp_path / "unused.csv")])
    main()
    assert capsys.readouterr().out == "SLOs not yet defined\n"


def test_reads_only_burstgpt_thresholds_and_outputs_json(tmp_path, monkeypatch, capsys):
    slos = tmp_path / "slos.yaml"
    slos.write_text("targets:\n  ChatGPT-API log: {ttft_p95_s: 1.5, itl_p95_s: 0.08}\n"
                    "  GPT-4-API log: {ttft_p95_s: 2}\n", encoding="utf-8")
    assert thresholds(slos) == TARGETS
    path = tmp_path / "requests.csv"
    path.write_text("group,started_s,ok,ttft_s,itl_s\n"
                    f"{GROUP},1,True,1,0.04\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["goodput", "--slos", str(slos), "--duration-s", "10", "--requests", str(path)])
    main()
    assert json.loads(capsys.readouterr().out)["covered_group_goodput_req_per_s"] == 0.1
