from pathlib import Path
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
    env = dict(git_commit="fixture", gpu_name="fixture", gpu_driver=None, vllm_version=None,
               gpu_power_limit_w=None, vllm_flags={"max_model_len": 4096, "gpu_memory_utilization": 0.85})
    output = evidence.summarize_environment(env, [
        {"concurrency": 64, "gpu_clock_avg": float("nan"), "vllm_engine_cpu_avg": 108,
         "prefix_cache_status": "unavailable"}])
    assert not output["evidence_complete"]
    assert set(output["missing_evidence"]) >= {"gpu_driver", "vllm_flags.max_num_seqs",
                                               "level.64.prefix_cache_hit_rate", "level.64.other_gpu_memory_after_mib"}
    assert output["windows"][0]["gpu_clock_avg"] is None
    assert output["windows"][0]["vllm_engine_cpu_avg"] == 108
