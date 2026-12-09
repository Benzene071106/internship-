from pathlib import Path
import json
import subprocess
from types import SimpleNamespace

import pytest

from b200.loadtest import parse_metrics
from b200 import run_evidence as evidence


FIXTURES = Path(__file__).with_name("fixtures")


def test_prefix_cache_uses_window_deltas_and_ignores_deprecated_duplicates():
    def read(name):
        return parse_metrics((FIXTURES / name).read_text(encoding="utf-8"))
    before, after = read("vllm_prefix_before.prom"), read("vllm_prefix_after.prom")
    after["vllm:gpu_prefix_cache_hits_total"] = [("", 3000)]
    assert evidence.prefix_cache(before, after, True) == {
        "prefix_cache_status": "measured", "prefix_cache_hit_rate": 0.4,
        "prefix_cache_hits": 40, "prefix_cache_queries": 100}
    legacy = lambda metrics: {key.replace("vllm:prefix", "vllm:gpu_prefix").removesuffix("_total"): row
                              for key, row in metrics.items() if key.startswith("vllm:prefix")}
    assert evidence.prefix_cache(legacy(before), legacy(after), None)["prefix_cache_hit_rate"] == 0.4


@pytest.mark.parametrize(("enabled", "queries", "hits", "status"), [
    (False, 20, 12, "caching disabled"),
    (None, 20, 12, "no queries"),
    (True, 19, 28, "unavailable"),
    (None, 40, None, "unavailable"),
    (None, 25, 30, "unavailable"),
])
def test_prefix_cache_missing_reset_disabled_and_zero_queries(enabled, queries, hits, status):
    before = parse_metrics("vllm:prefix_cache_queries_total 20\nvllm:prefix_cache_hits_total 12")
    after = parse_metrics(f"vllm:prefix_cache_queries_total {queries}\n"
                          + (f"vllm:prefix_cache_hits_total {hits}" if hits is not None else ""))
    actual = evidence.prefix_cache(before, after, enabled)
    assert actual["prefix_cache_status"] == status and actual["prefix_cache_hit_rate"] is None


def test_server_settings_only_export_allowlisted_flags(tmp_path):
    path = tmp_path / "vllm.log"
    path.write_text("INFO vLLM API server version 0.11.1\n"
                    "INFO non-default args: {'max_model_len': 4096, 'api_key': 'synthetic-secret'}\n"
                    "INFO Initializing a V1 LLM engine (v0.11.1) with config: "
                    "tensor_parallel_size=1, enable_prefix_caching=False, max_num_batched_tokens=8192\n",
                    encoding="utf-8")
    assert evidence.server_config(path) == (
        "0.11.1", dict(max_model_len=4096, tensor_parallel_size=1, enable_prefix_caching=False,
                       max_num_batched_tokens=8192))


def test_peer_memory_only_reported_if_vllm_pid_visible_to_nvml():
    server = SimpleNamespace(pid=10, children=lambda **kw: [SimpleNamespace(pid=12)])
    peers = [SimpleNamespace(pid=12, usedGpuMemory=100 * 1024**2),
             SimpleNamespace(pid=25, usedGpuMemory=200 * 1024**2)]
    nvml = SimpleNamespace(nvmlDeviceGetComputeRunningProcesses=lambda device: peers)
    psutil = SimpleNamespace(Error=RuntimeError)
    assert evidence.other_compute_memory_mib(nvml, "gpu", server, psutil) == 200
    peers[1].usedGpuMemory = 2**64 - 1
    assert evidence.other_compute_memory_mib(nvml, "gpu", server, psutil) is None
    peers.pop(0)
    assert evidence.other_compute_memory_mib(nvml, "gpu", server, psutil) is None


def test_environment_flags_missing_fields_instead_of_zero():
    summary = {"points": [{"concurrency": 64, "gpu_clock_avg": float("nan")}]}
    before = {"server_config": (None, {"max_model_len": 4096, "gpu_memory_utilization": 0.85}),
              "engine": {"at": 10, "seconds": {"12:1.0": 2}}}
    after = {"engine": {"at": 20, "seconds": {"12:1.0": 12.8}}}
    evidence.enrich(summary, [], "fixture", before, after)
    output = summary["environment"]
    assert not output["evidence_complete"]
    assert set(output["missing_evidence"]) >= {"gpu_driver", "vllm_flags.max_num_seqs",
                                               "level.64.prefix_cache_hit_rate", "other_gpu_memory_after_mib"}
    assert output["windows"][0]["gpu_clock_avg"] is None
    assert output["engine_cpu_pct_run"] == 108


def test_bounded_capture_and_malformed_evidence_do_not_replace_existing_values(monkeypatch):
    def timeout(command, **kwargs):
        assert kwargs["timeout"] == 5
        raise subprocess.TimeoutExpired(command, 5)

    monkeypatch.setattr(evidence.subprocess, "run", timeout)
    assert evidence.capture(Path("."), None, 1, before=True) == {"errors": {"worker": "TimeoutExpired"}}
    summary = {"points": [{"concurrency": 64, "ttft_p95_s_client": 0.125}]}
    evidence.enrich(summary, [], None, {"engine": "invalid"}, {"engine": 1})
    assert summary["points"][0]["ttft_p95_s_client"] == 0.125
    assert not summary["environment"]["evidence_complete"]
    assert "enrich" in summary["environment"]["capture_errors"]


def test_recorded_summary_is_byte_identical_after_projecting_existing_fields():
    point = json.loads((FIXTURES / "t16_recorded_point.json").read_text(encoding="utf-8"))
    # c999da3 summary writer fields, field order and JSON encoder options.
    old = dict(model=point["model"], load_mode="closed-loop", arrival_rate_req_per_s=None,
               seed=7, knee_between=(16, 32), points=[point])
    serialize = lambda value: json.dumps(value, indent=2, default=str).encode("utf-8")
    old_bytes = serialize(old)
    new = json.loads(old_bytes)
    metric_windows = [(parse_metrics((FIXTURES / name).read_text(encoding="utf-8")))
                      for name in ("vllm_prefix_before.prom", "vllm_prefix_after.prom")]
    evidence.enrich(new, [tuple(metric_windows)], "fixture", {}, {})
    projected = {key: value for key, value in new.items() if key in old}
    projected["points"] = [{key: value for key, value in new["points"][0].items() if key in point}]
    assert serialize(projected) == old_bytes
    assert set(new) - set(old) == {"git_commit", "environment"}
    assert set(new["points"][0]) - set(point) == {
        "prefix_cache_status", "prefix_cache_hit_rate", "prefix_cache_hits", "prefix_cache_queries"}


def test_capture_is_outside_entire_request_run(tmp_path, monkeypatch):
    import asyncio
    import sys
    from contextlib import asynccontextmanager
    from b200 import loadtest

    events = []

    @asynccontextmanager
    async def session(**kwargs):
        events.append("session-open")
        yield object()
        events.append("session-drained")

    async def sample_until_stopped(stop):
        await stop.wait()

    async def run_level(session, base, model, pool, args, level, sampler, lo, hi):
        events.append(f"requests-{level}")
        return dict(concurrency=level, completed=10, errors=0, out_tok_per_s_server=1,
                    ttft_p95_s=0.1, client_cpu_avg=0, gpu_util_avg=0, drained=True,
                    valid=True, status="complete", invalid_reason="")

    def capture(*args, before):
        events.append("capture-before" if before else "capture-after")
        return {"errors": {"worker": "TimeoutExpired"}}

    monkeypatch.setitem(sys.modules, "aiohttp", SimpleNamespace(
        TCPConnector=dict, ClientTimeout=dict, ClientSession=session))
    monkeypatch.setattr(loadtest, "Sampler", lambda *_: SimpleNamespace(run=sample_until_stopped))
    monkeypatch.setattr(loadtest, "run_level", run_level)
    monkeypatch.setattr(loadtest, "print_table", lambda *_: None)
    monkeypatch.setattr(evidence, "capture", capture)
    monkeypatch.setattr(evidence, "git_commit", lambda *_: "fixture")
    out = tmp_path / "points.csv"
    args = loadtest.parse_args(["--model", "m", "--levels", "1,2", "--out", str(out)])
    assert asyncio.run(loadtest.main(args)) == 0
    assert events == ["capture-before", "session-open", "requests-1", "requests-2",
                      "session-drained", "capture-after"]
    summary = json.loads(out.with_name("points_summary.json").read_text(encoding="utf-8"))
    assert summary["environment"]["capture_errors"]["after"]["worker"] == "TimeoutExpired"
