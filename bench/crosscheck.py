"""Use the same ordered request corpus for both closed-loop cross-check clients."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

from b200.loadtest import read_completion_stream


def prompt_count(concurrency, dry):
    return max(512 if dry else 2048, 4 * concurrency)


def make_corpus(path, model, shape, count):
    # Both are already in the vLLM environment. Keep imports lazy for CPU fixtures.
    from transformers import AutoTokenizer
    from vllm.benchmarks.datasets import RandomDataset

    tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True)
    input_tokens, output_tokens = shape
    samples = RandomDataset(random_seed=7).sample(
        tokenizer, count + max(16, count // 10), input_len=input_tokens, output_len=output_tokens)
    prompts = [row.prompt for row in samples if len(tokenizer(row.prompt).input_ids) == input_tokens][:count]
    if len(prompts) != count:
        raise RuntimeError("Could not generate the declared number of exact-length cross-check prompts")
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as file:
        file.writelines(json.dumps({"prompt": prompt}) + "\n" for prompt in prompts)
    Path(file.name).replace(path)
    return prompts


def native_command(base, model, output_tokens, concurrency, corpus, count, directory, cache_salt):
    return [
        "vllm", "bench", "serve", "--backend", "openai", "--base-url", base, "--model", model,
        "--dataset-name", "custom", "--dataset-path", str(corpus), "--skip-chat-template",
        "--disable-shuffle", "--no-oversample", "--custom-output-len", str(output_tokens),
        "--num-prompts", str(count), "--seed", "7", "--request-rate", "inf",
        "--max-concurrency", str(concurrency), "--num-warmups", str(concurrency),
        "--ignore-eos", "--temperature", "0", "--disable-tqdm", "--save-result", "--save-detailed",
        "--extra-body", json.dumps({"min_tokens": output_tokens, "cache_salt": cache_salt}),
        "--metadata", "corpus_sha256=" + hashlib.sha256(corpus.read_bytes()).hexdigest(),
        "--result-dir", str(directory), "--result-filename", "vllm.json",
        "--percentile-metrics", "ttft,tpot,e2el", "--metric-percentiles", "50,95",
    ]


async def measure(prompts, concurrency, send):
    gate = asyncio.Semaphore(concurrency)

    async def one(prompt):
        async with gate:
            return await send(prompt)

    # The native CLI sends its readiness request and all warm-ups using the first prompt.
    if await one(prompts[0]) is None:
        raise RuntimeError("Cross-check readiness request failed")
    prelude = await asyncio.gather(*(one(prompts[0]) for _ in range(concurrency)))
    if any(ttft is None for ttft in prelude):
        raise RuntimeError("Cross-check warm-up request failed")

    start = perf_counter()
    samples = await asyncio.gather(*(one(prompt) for prompt in prompts))
    duration = perf_counter() - start
    observed = sorted(ttft for ttft in samples if ttft is not None)
    p95 = None
    if observed:
        # Match NumPy's default interpolation, also used by the native CLI.
        rank = 0.95 * (len(observed) - 1)
        lower = int(rank)
        upper = min(lower + 1, len(observed) - 1)
        p95 = observed[lower] + (rank - lower) * (observed[upper] - observed[lower])
    return {"req_per_s": len(observed) / duration, "ttft_p95_s_client": p95,
            "ttft_samples_client": len(observed), "completed": len(observed),
            "failed": len(samples) - len(observed), "ttfts_s": samples,
            "duration_s": duration, "valid": str(len(observed) == len(prompts))}


async def run(base, model, output_tokens, concurrency, prompts, cache_salt):
    import aiohttp

    api_key = os.environ.get("OPS_API_KEY")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    connector = aiohttp.TCPConnector(limit=concurrency, limit_per_host=concurrency)
    async with aiohttp.ClientSession(connector=connector, headers=headers, trust_env=True) as session:
        async def send(prompt):
            body = {"model": model, "prompt": prompt, "temperature": 0.0, "repetition_penalty": 1.0,
                    "max_tokens": output_tokens, "min_tokens": output_tokens, "ignore_eos": True,
                    "stream": True, "stream_options": {"include_usage": True}, "cache_salt": cache_salt}
            start = perf_counter()
            try:
                async with session.post(base.rstrip("/") + "/v1/completions", json=body) as response:
                    if response.status == 200:
                        return (await read_completion_stream(response.content, start))[1]
            except (aiohttp.ClientError, TimeoutError, ValueError):
                return None
            return None

        return await measure(prompts, concurrency, send)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--shape", nargs=2, type=int, required=True)
    parser.add_argument("--concurrency", type=int, required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache-salt", required=True)
    args = parser.parse_args()
    corpus = args.out / "corpus.jsonl"
    prompts = make_corpus(corpus, args.model, args.shape, args.count)
    result = asyncio.run(run(args.base, args.model, args.shape[1], args.concurrency, prompts, args.cache_salt))
    result.update(corpus_sha256=hashlib.sha256(corpus.read_bytes()).hexdigest(),
                  planned_requests=args.count, warmup_requests=args.concurrency)
    (args.out / "client_summary.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n",
                                                   encoding="utf-8")


if __name__ == "__main__":
    main()
