"""Adapter for the pinned independent GuideLLM client."""
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path

from b200.prefix_cache import PREFIX_CACHE_REASON
from bench.gateway_results import MIN_P95_REQUESTS


VERSION = "0.9.0"
TTFT_LIMIT = 0.15
THROUGHPUT_LIMIT = 0.10


def venv_bin():
    return Path.home() / "venvs" / "guidellm" / "bin"


def build_corpus(source, destination, shape, count):
    raw = source.read_bytes()
    prompts = [json.loads(line)["prompt"] for line in raw.splitlines()]
    if len(prompts) != count or any(not isinstance(prompt, str) for prompt in prompts):
        raise ValueError("GuideLLM corpus does not match the planned request count")
    rows = [dict(prompt=prompt, prompt_tokens_count=shape[0], output_tokens_count=shape[1])
            for prompt in prompts]
    with destination.open("x", encoding="utf-8") as file:
        json.dump({"data": rows}, file)
    return sha256(raw).hexdigest()


def command(base, model, output_tokens, concurrency, count, directory, dry, cache_salt):
    backend = {"kind": "openai_http", "target": base, "model": model,
               "request_format": "/v1/completions", "extras": {"body": {
                   "temperature": 0.0, "min_tokens": output_tokens, "max_tokens": output_tokens,
                   "ignore_eos": True, "cache_salt": cache_salt}}}
    argv = [str(venv_bin() / "guidellm"), "run", "--backend", json.dumps(backend),
            "--profile", f"kind=concurrent,streams={concurrency}",
            "--data", json.dumps({"kind": "json_file", "path": str(directory / "corpus.json"),
                                  "load_kwargs": {"field": "data"}}),
            "--data-loader", "kind=pytorch,shuffle=false,num_workers=0",
            "--tokenizer", f"kind=huggingface_auto,model={model},load_kwargs.local_files_only=true",
            "--seed", "kind=static,value=7", "--constraint", f"kind=max_requests,count={count}",
            "--output", json.dumps({"kind": "json", "path": str(directory / "guidellm.json")})]
    if dry:
        argv.extend(["--constraint", "kind=max_duration,seconds=30"])
    return argv


def parse_report(path):
    """Read the one-strategy JSON shape emitted by GuideLLM 0.9.0."""
    try:
        benchmark, = json.loads(path.read_text(encoding="utf-8"))["benchmarks"]
        counts = benchmark["scheduler_metrics"]["requests_made"]
        metrics = benchmark["metrics"]
        ttft = metrics["time_to_first_token_ms"]["successful"]
        throughput = metrics["requests_per_second"]["successful"]
        completed, incomplete, errored = (counts[key] for key in ("successful", "incomplete", "errored"))
        if any(type(value) is not int or value < 0 for value in (completed, incomplete, errored)):
            raise ValueError("invalid request counts")
        sample_count = ttft["count"] if ttft else 0
        if type(sample_count) is not int or not 0 <= sample_count <= completed:
            raise ValueError("invalid TTFT count")
        return {"completed": completed, "failed": incomplete + errored,
                "ttft_samples": sample_count,
                "ttft_p95_ms": measured_number(ttft["percentiles"]["p95"]) if ttft else None,
                "throughput_req_per_s": measured_number(throughput["mean"]) if throughput else None}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid GuideLLM 0.9.0 single-strategy report") from exc


def measured_number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def compare_metric(left, right, limit, names):
    delta = None
    if all(isinstance(value, (int, float)) and math.isfinite(value)
           for value in (left, right)) and right > 0:
        delta = (left - right) / right
    return {names[0]: left, names[1]: right, "relative_delta": delta,
            "relative_limit": limit,
            "status": "missing" if delta is None else "PASS" if abs(delta) <= limit else "FAIL"}


def comparison(ours, native, guide, count):
    seconds = ours.get("ttft_p95_s_client")
    clients = {
        "ours": {"completed": ours["completed"], "failed": ours["failed"],
                 "ttft_samples": ours["ttft_samples_client"],
                 "ttft_p95_ms": seconds * 1000 if seconds is not None else None,
                 "throughput_req_per_s": ours["req_per_s"]},
        "vllm_bench_serve": {"completed": native["completed"], "failed": native["failed"],
                            "ttft_samples": native["completed"], "ttft_p95_ms": native.get("p95_ttft_ms"),
                            "throughput_req_per_s": native.get("request_throughput")},
        "guidellm": guide,
    }
    pairs = {}
    for left, right in combinations(clients, 2):
        names = (left, right)
        a, b = (clients[name] for name in names)
        ttft = compare_metric(a["ttft_p95_ms"], b["ttft_p95_ms"], TTFT_LIMIT, names)
        rps = compare_metric(a["throughput_req_per_s"], b["throughput_req_per_s"], THROUGHPUT_LIMIT, names)
        reasons = []
        if any(row.get("invalid_reason") == PREFIX_CACHE_REASON for row in (a, b)):
            reasons.append(PREFIX_CACHE_REASON)
        if any(row["completed"] != count or row["failed"] for row in (a, b)):
            reasons.append("request count mismatch or errors")
        if min(a["ttft_samples"], b["ttft_samples"]) < MIN_P95_REQUESTS:
            reasons.append("low TTFT sample count")
        reasons.extend(key for key, metric in (("TTFT p95", ttft), ("throughput", rps))
                       if metric["status"] != "PASS")
        pairs[f"{left}_vs_{right}"] = {"verdict": "FAIL" if reasons else "PASS", "reasons": reasons,
                                      "ttft_p95_ms": ttft, "throughput_req_per_s": rps}
    failed = [name for name, pair in pairs.items() if pair["verdict"] == "FAIL"]
    return {"clients": clients, "pairs": pairs, "failed_pairs": failed, "verdict": "FAIL" if failed else "PASS"}
