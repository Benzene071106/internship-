import json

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
