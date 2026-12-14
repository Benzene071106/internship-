import json

import pytest

from bench.b200_gateway_results import paired_ttft
from bench.gateway_results import criteria, result_row, save_results


def arm():
    return {"ttft_p95_ms": 25.0, "itl_p50_ms": 30.0, "itl_p95_ms": 50.0,
            "e2e_p95_ms": 500.0, "tokens_per_s": 1000.0,
            "gateway_cpu_pct": 10.0, "gateway_rss_mib": 40.0}


def test_all_criteria_and_exact_boundaries():
    direct = arm()
    gateway = dict(direct, ttft_p95_ms=29.0, itl_p95_ms=51.0, e2e_p95_ms=510.0,
                   tokens_per_s=980.0, gateway_cpu_pct=49.99, ttft_gap_p95_ms=5.0)
    assert all(check["pass"] for check in criteria(direct, gateway, paired=True).values())

    gateway.update(ttft_p95_ms=30.0, itl_p95_ms=51.01, e2e_p95_ms=489.9,
                   tokens_per_s=1020.1, gateway_cpu_pct=50.0, ttft_gap_p95_ms=None)
    checks = criteria(direct, gateway, paired=True)
    assert {key for key, check in checks.items() if not check["pass"]} == {
        "added_ttft_p95_ms", "itl_p95_change_pct", "e2e_p95_change_pct",
        "throughput_change_pct", "gateway_cpu_pct", "ttft_gap_p95_ms",
    }
    assert not criteria(dict(direct, tokens_per_s=0), gateway)["throughput_change_pct"]["pass"]


def test_results_json_keeps_trials_metadata_and_paired_ranges(tmp_path):
    first = arm()
    second = dict(first, ttft_p95_ms=30.0)
    trials = [
        {"direct": first, "gateway": dict(first, ttft_p95_ms=26.0, gateway_rss_mib=45.0)},
        {"direct": second, "gateway": dict(second, ttft_p95_ms=33.0, gateway_rss_mib=47.0)},
        {"direct": first, "gateway": dict(first, ttft_p95_ms=27.0, gateway_rss_mib=46.0)},
    ]
    rows = [result_row(64, mode, trials) for mode in ("stream=true", "stream=false")]
    metadata = {"os": "Windows", "python": "3.12", "uvloop": False, "cpu_count": 8, "git_commit": "abc"}
    path = tmp_path / "results.json"
    saved = save_results(path, metadata, {"levels": [64], "repeats": 3}, rows)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == saved
    assert data["schema_version"] == "1"
    assert data["metadata"] == metadata
    assert data["workload"] == {"levels": [64], "repeats": 3}
    assert data["pass"] is True
    assert {row["mode"] for row in data["rows"]} == {"stream=true", "stream=false"}
    row = data["rows"][0]
    assert row["trials"] == trials
    assert row["metrics"]["ttft_p95_ms"]["delta"] == {"median": 2, "min": 1, "max": 3}
    assert row["metrics"]["gateway_rss_mib"]["gateway"] == {"median": 46, "min": 45, "max": 47}


def test_b200_pairs_only_successful_window_requests_and_fails_on_a_missing_trace(tmp_path):
    path = tmp_path / "requests.csv"
    path.write_text("in_measurement_window,started_in_measurement_window,ok,trace_id,ttft_s\n"
                    "True,False,True,warmup,0.125\nTrue,True,False,error,0.125\n"
                    "True,True,True,first,0.125\nFalse,True,True,second,0.250\n", encoding="utf-8")
    gateway_log = {"first": {"status": "ok", "ttft_s": 0.12109375},
                   "second": {"status": "ok", "ttft_s": 0.248046875}}
    assert paired_ttft(path, gateway_log) == (3.90625, 2, 2)
    del gateway_log["second"]
    assert paired_ttft(path, gateway_log) == (None, 1, 2)


def test_proc_cpu_sample_sums_only_the_owned_process_groups(tmp_path, monkeypatch):
    from bench import b200_gateway_results

    def stat(pid, group, user, kernel):
        process = tmp_path / str(pid)
        process.mkdir()
        fields = ["R", "1", str(group), *["0"] * 8, str(user), str(kernel)]
        (process / "stat").write_text(f"{pid} (worker (thread pool)) {' '.join(fields)}", encoding="utf-8")

    stat(11, 11, 40, 10)
    stat(42, 42, 20, 5)
    stat(43, 42, 50, 25)
    stat(44, 44, 500, 500)
    monkeypatch.setattr(b200_gateway_results, "Path", lambda _: tmp_path)
    monkeypatch.setattr(b200_gateway_results.os, "sysconf", lambda _: 100, raising=False)
    snapshot = b200_gateway_results.cpu_snapshot(11, 42)
    assert snapshot["gateway_cpu_s"] == 0.5
    assert snapshot["vllm_cpu_s"] == 1.0


def test_abab_noise_and_verdict_priority():
    from bench.b200_gateway_results import metric_result, overall

    def check(key, d1, d2, g1, g2):
        arms = {arm: {key: value} for arm, value in zip(
            ("direct_1", "direct_2", "gateway_1", "gateway_2"), (d1, d2, g1, g2))}
        return metric_result(key, arms)

    assert check("ttft_p95_ms", 200, 204, 205, 208)["verdict"] == "PASS"
    assert check("ttft_p95_ms", 200, 210, 220, 230)["verdict"] == "INCONCLUSIVE"
    assert check("ttft_p95_ms", 200, 204, 209, 210)["verdict"] == "FAIL"
    noisy = check("tokens_per_s", 98, 102, 115, 120)
    assert (noisy["noise_pct"], noisy["delta_pct"], noisy["verdict"]) == (4, 17.5, "INCONCLUSIVE")
    assert check("tokens_per_s", 100, 100, 94, 96)["verdict"] == "FAIL"
    assert check("tokens_per_s", 100, 100, 103, 103)["verdict"] == "FAIL"
    assert check("ttft_p95_ms", 200, 200, 205, 205)["verdict"] == "FAIL"
    assert check("gateway_cpu_pct", 0, 0, 50, 52)["verdict"] == "FAIL"
    assert check("ttft_gap_p95_ms", None, None, 4, 5)["verdict"] == "PASS"
    assert check("ttft_gap_p95_ms", None, None, 1, 6)["verdict"] == "FAIL"
    assert check("ttft_gap_p95_ms", None, None, None, 4)["verdict"] == "FAIL"
    assert overall(["PASS", "INCONCLUSIVE"]) == "INCONCLUSIVE"
    assert overall(["INCONCLUSIVE", "FAIL"]) == "FAIL"
    assert overall(["PASS", "PASS"]) == "PASS"


def test_poisson_arms_have_identical_arrivals_and_prompt_seeds():
    from b200.loadtest import poisson_schedule

    schedule = list(poisson_schedule(20, 120, 7))
    assert schedule == list(poisson_schedule(20, 120, 7))
    assert schedule != list(poisson_schedule(20, 120, 8))
    offsets, seeds = zip(*schedule)
    assert 0 < offsets[0] < offsets[-1] < 120
    assert list(offsets) == sorted(set(offsets))
    assert len(set(seeds)) == len(offsets) > 2000


def test_abab_report_keeps_noisy_data_and_pairs_each_gateway_arm(tmp_path):
    from bench.b200_gateway_results import ARMS, report

    directories = {}
    for arm in ARMS:
        directory = tmp_path / arm
        directory.mkdir()
        directories[arm] = directory
        ttft = 0.2 if arm == "direct_1" else 0.3
        (directory / f"10-{arm}.csv").write_text(
            "ttft_p95_s_client,itl_p50_s_client,itl_p95_s_client,e2e_p95_s_client,"
            "out_tok_per_s_client,gateway_cpu_pct,vllm_cpu_pct,valid,invalid_reason,drained,ttft_samples_client,itl_samples_client,completed\n"
            f"{ttft},0.02,0.03,2,640,10,100,True,,True,200,200,200\n")
        if arm.startswith("gateway"):
            traces = [f"{arm}-{index}" for index in range(200)]
            (directory / f"10-{arm}_requests.csv").write_text(
                "trace_id,in_measurement_window,ok,ttft_s\n"
                + "".join(f"{trace},True,True,0.302\n" for trace in traces), encoding="utf-8")
            (directory / "gateway_requests.jsonl").write_text(
                "".join(json.dumps(dict(trace_id=trace, status="ok", ttft_s=0.3)) + "\n"
                        for trace in traces), encoding="utf-8")
    assert report(tmp_path, "fixture", {10: directories}, 30) == "INCONCLUSIVE"
    result = json.loads((tmp_path / "acceptance.json").read_text())
    metrics = result["rows"][0]["metrics"]
    assert metrics["ttft_p95_ms"]["noise_pct"] == 40
    assert metrics["ttft_gap_p95_ms"]["verdict"] == "PASS"
    assert "Overall: INCONCLUSIVE" in (tmp_path / "acceptance.md").read_text()
    warmup = tmp_path / "warmup"
    warmup.mkdir()
    (warmup / "10-warmup.csv").write_text("discarded payload", encoding="utf-8")
    (warmup / "10-warmup_summary.json").write_text('{"cache_salt": "warmup-only"}', encoding="utf-8")
    warmed_dir = tmp_path / "with-warmup"
    warmed_dir.mkdir()
    assert report(warmed_dir, "fixture", {10: {"warmup": warmup, **directories}}, 30) == "INCONCLUSIVE"
    warmed = json.loads((warmed_dir / "acceptance.json").read_text(encoding="utf-8"))
    assert warmed["warmup"] == {"gpu_samples": [], "warmup": True, "scored": False, "rate": 10, "duration_s": 30,
                                "summary": "../warmup/10-warmup_summary.json", "cache_salt": "warmup-only"}
    assert warmed["rows"] == result["rows"] and warmed["limits"] == result["limits"]

    first = directories["direct_1"] / "10-direct_1.csv"
    first.write_text(first.read_text(encoding="utf-8").replace("\n0.2,", "\n0.3,"), encoding="utf-8")
    result_dir = tmp_path / "failed-controls"
    result_dir.mkdir()
    assert report(result_dir, "fixture", {10: directories}, 30, controls_failed=True) == "INCONCLUSIVE"
    gated = json.loads((result_dir / "acceptance.json").read_text())
    assert gated["reason"] == "gateway controls failed" and gated["raw_verdict"] == "PASS"
    for arm, path in directories.items():
        csv_path = path / f"10-{arm}.csv"
        csv_path.write_text(csv_path.read_text().replace(",200,200,200", ",199,199,199"))
    low_n_dir = tmp_path / "low-n"
    low_n_dir.mkdir()
    report(low_n_dir, "fixture", {10: directories}, 30)
    low_n = json.loads((low_n_dir / "acceptance.json").read_text())
    metric = low_n["rows"][0]["metrics"]["ttft_p95_ms"]
    assert metric["reason"] == "low n" and metric["direct_1"] is None


def test_control_expectations():
    from bench.gateway_controls import control_ok

    assert control_ok("aa", "PASS", -2.99)
    assert not control_ok("aa", "PASS", -3)
    assert not control_ok("aa", "INCONCLUSIVE", 0)
    assert control_ok("delay10", "FAIL", 7)
    assert control_ok("delay10", "FAIL", 13)
    assert not control_ok("delay10", "FAIL", 13.01)
    assert not control_ok("delay10", "PASS", 10)
    # Gateway overhead of 2.5 ms pushes the raw delta to 14 ms; net of normal it is 11.5 ms.
    assert not control_ok("delay10", "FAIL", 14)
    assert control_ok("delay10", "FAIL", 14, baseline=2.5)
    assert not control_ok("delay10", "FAIL", 9, baseline=2.5)
    assert not control_ok("delay10", "FAIL", None)
    assert control_ok("none", "PASS", 0)
    assert control_ok("none", "INCONCLUSIVE", 5)
    assert not control_ok("none", "FAIL", 0)


def test_controls_summary_duration_matches_run(tmp_path, monkeypatch):
    from bench.gateway_controls import summary

    directory = tmp_path / "aa"
    directory.mkdir()
    data = dict(control="aa", duration_s=60, verdict="PASS",
                rows=[dict(rate=10, valid=True, metrics={"ttft_p95_ms": {"delta_ms": 1, "noise_pct": 0}})])
    path = directory / "acceptance.json"
    monkeypatch.delenv("CONTROL_DURATION", raising=False)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert summary(tmp_path, controls=("aa",))
    monkeypatch.setenv("CONTROL_DURATION", "120")
    assert not summary(tmp_path, controls=("aa",))
    data["duration_s"] = 120
    path.write_text(json.dumps(data), encoding="utf-8")
    assert summary(tmp_path, controls=("aa",))

@pytest.mark.parametrize(("pre", "post", "expected"), [
    (True, True, ("PASS", "")),
    (False, True, ("INCONCLUSIVE", "controls bracket failed: pre")),
    (True, False, ("INCONCLUSIVE", "controls bracket failed: post")),
    (False, False, ("INCONCLUSIVE", "controls bracket failed: pre|post")),
])
def test_bracket_verdict_matrix(pre, post, expected):
    from bench.b200_gateway_results import bracket_verdict

    assert bracket_verdict("PASS", {"pre": pre, "post": post}) == expected
    if pre and post:
        assert bracket_verdict("FAIL", {"pre": pre, "post": post}) == ("FAIL", "")


def test_external_load_flag_is_diagnostic_only(tmp_path, monkeypatch):
    from bench import b200_gateway_results as result

    warmup = tmp_path / "10-warmup_gpu.csv"
    arm = tmp_path / "10-direct_1_gpu.csv"
    warmup.write_text("fixture, 30, 1024\n", encoding="utf-8")
    arm.write_text("fixture, 51, 1024\n", encoding="utf-8")
    samples = result.gpu_samples(tmp_path, 10, "direct_1")
    arms = {"direct_1": {"valid": True, "gpu_samples": samples}}
    monkeypatch.setattr(result, "rate_result", lambda *_: dict(rate=10, verdict="PASS", valid=True, metrics={}, arms=arms))
    brackets = {"pre": True, "post": True}
    assert result.report(tmp_path, "fixture", {10: {"warmup": tmp_path}}, 120, brackets=brackets) == "PASS"
    reported = json.loads((tmp_path / "acceptance.json").read_text(encoding="utf-8"))
    assert reported["rows"][0]["arms"]["direct_1"]["external_load_suspected"] is True
    assert "external load suspected" in (tmp_path / "acceptance.md").read_text(encoding="utf-8")
