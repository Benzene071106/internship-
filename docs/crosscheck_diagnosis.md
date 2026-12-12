# Cross-check diagnosis from the two December 11 dry runs

Both runs used the 256:64 shape at concurrency 64. Client TTFT p95 was substantially higher in the native arm in both runs, while request throughput differed by less than 6%. The client implementations and logs show workload and timing differences in both runs. The published results cannot attribute the tail gap to any one difference.

| Dry run | Our client TTFT p95 | Native TTFT p95 | Our / native TTFT samples | Our / native req/s | Relative difference in req/s |
|---|---:|---:|---:|---:|---:|
| Shared GPU | 3,208.5 ms | 5,302.8 ms | 447 / 383 | 12.765 / 12.663 | +0.81% |
| Clean GPU | 2,288.5 ms | 3,535.0 ms | 576 / 512 | 17.064 / 16.105 | +5.95% |

Sources for both rows. [Shared-GPU comparison](https://github.com/Benzene071106/internship-/blob/f294948/results/night-2026-12-11-dry-run/crosscheck/report-5x6v3dau/comparison_summary.json) ? [Clean-GPU comparison](https://github.com/Benzene071106/internship-/blob/f294948/results/night-2026-12-11-dry-run-2/crosscheck/report-jrdjap9q/comparison_summary.json)

## December 12 handoff

Claude's handoff records the subsequent real run as 2279 vs 1389 ms at c=64 (+64%) and 3720 vs 5169 ms at c=384 (-28%), ours vs native. The sign at c=64 reversed relative to the clean dry run. These two real-run values come from that handoff and were not validated against raw files on the laptop. A fixed directional correction would be unsupported.

## What each client measured

| Dimension | Our `b200.loadtest` arm | Native `vllm bench serve` arm |
|---|---|---|
| Prompt construction | Sends raw lists of exactly 256 token IDs. A seed-7 pool of 64 random lists supplies the suffix. Each request picks a pool member and draws a new random first ID from 1,000?30,000. Prompts vary by request. The same suffix can recur and exact repeats are possible. | vLLM 0.11.1 `RandomDataset`, seed 7, fixed 256 input / 64 output targets, range ratio 0 and prefix length 0. Each sample starts from its own offset in a reproducible token sequence. The client decodes and adjusts the tokens, then sends text to the completions endpoint. |
| Prefix-cache hits | Changing the first ID disrupts block-prefix reuse. Sampled engine logs show 0.0% during our measured arms in both runs. | The dataset has no configured common prefix. Sampled engine logs show roughly 0.0?0.1% during the native attempts, with 0.2% in the clean run's trailing engine sample. The readiness prompt is also included in the timed dataset, so at least that prompt can reuse cached blocks. These statistics are engine-wide and do not identify which requests hit. |
| Warm-up | Both dry-run logs show a 1 s closed-loop warm-up at the target concurrency. It drains before the 30 s arrival window begins. | Both invocations had `num_warmups=0`. An untimed readiness generation uses the first benchmark prompt before the timer starts. There is no vLLM benchmark warm-up batch. |
| Request population | Runs up to 64 closed-loop workers for 30 s. There is no predetermined request count. 447 and 576 successful measured-start requests produced client TTFTs. | Queues a predetermined batch at infinite offered rate, with a 64-request semaphore. The count is `max(concurrency, ceil(our req/s ? target seconds))`, yielding 383 and 512. All 383 and 512 succeeded. |
| Latency and throughput windows | TTFT p95 uses successful starts in the measurement window, including those that finish in the drain. Throughput counts successful finishes by the end-of-window metrics snapshot and divides by that window; trailing completions can contribute to TTFT without contributing to throughput. | The benchmark timer runs from dispatch to the last task's completion (30.25 s and 31.79 s). TTFT covers successful requests in the full batch, and throughput divides those completions by the same total elapsed time. |

The local rules are in [loadtest.py](https://github.com/Benzene071106/internship-/blob/b447842/b200/loadtest.py) and [night_queue.py](https://github.com/Benzene071106/internship-/blob/b447842/b200/night_queue.py). Native behavior comes from the pinned [dataset implementation](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/datasets.py#L401-L511), [client request body](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/lib/endpoint_request_func.py#L131-L201), and [readiness, warm-up and timing implementation](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/serve.py#L498-L688).

Prefix-cache observations come from the published engine samples during the shared run's 12:28:24?12:29:47 UTC cross-check and the clean run's 13:14:35?13:15:54 UTC cross-check, plus the first trailing log entry. The logs round cache rates and lack per-request attribution. [Shared engine log](https://github.com/Benzene071106/internship-/blob/f294948/results/night-2026-12-11-dry-run/server/start-01-s431khq_/vllm_20261211-122712-80962.log) ? [Clean engine log](https://github.com/Benzene071106/internship-/blob/f294948/results/night-2026-12-11-dry-run-2/server/start-01-pqs5cybm/vllm_20261211-131329-84835.log)

## Matched cross-check workload

Both arms now use one ordered JSONL text corpus generated from the cached model tokenizer and pinned vLLM random dataset. Our client measures first, then the native CLI reads the same corpus in custom-dataset mode with shuffling, oversampling and chat templating disabled. The paired counts are 512 requests per dry-run arm and 2048 per configured real arm. Both cap concurrency, send an untimed first-prompt readiness generation, then discard one warm-up request per slot using that first prompt. All timed requests run to completion. Each arm uses a separate prefix-cache salt and retains raw TTFT samples locally. The report refuses a corpus-hash or request-count mismatch.

The two independent clients still compare TTFT p95 and request throughput with the existing 15% and 10% limits. The aligned client uses the native percentile interpolation and a complete-cohort timing window. Ordinary Stage 0 and open-loop workload generation are unchanged. CPU-only fixtures verify the matched contract; direct DGX comparison remains pending.

[Native custom dataset](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/datasets.py#L1798-L1890) ? [Native measurement, warm-up and counters](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/serve.py#L498-L755)

## December 12 dry-run evidence

The measurements below come from the December 12 operator handoff. Paths
identify the run artifacts on the DGX. The December 12 artifacts were
unavailable on the published results branch during this update.

| Finding | Observation | Evidence |
|---|---|---|
| A/A with reused prompts | At 10 req/s, 256:64, TTFT p95 was 137.7 ms for direct_1 and about 52 ms for later arms. The same seeded prompts were reused. | `~/sweeps/night-2026-12-12-dry-run-4/gateway-controls/*/attempt-*/controls/aa/acceptance.json` and the same run's `server/start-*/vllm_*.log` |
| A/A after cache isolation | With per-arm salts from [#39](https://github.com/Benzene071106/internship-/pull/39), all four A/A arms measured 118–154 ms. About 150 ms is the observed uncached TTFT p95 for this workload. | `~/sweeps/night-2026-12-12-dry-run-5/gateway-controls/*/attempt-*/controls/aa/acceptance.json` |
| Port 8001 reuse | The TIME_WAIT fix landed in [#23](https://github.com/Benzene071106/internship-/pull/23). The gateway job completed 5/5 steps in dry run 4. | `~/sweeps/night-2026-12-12-dry-run-4/STATUS.md` and `queue_manifest.json` in that folder |
| Early F1 estimate | The 25.9% median TTFT APE may include cached prompts. Frequency and impact were unmeasured. Clean confirmation is pending. | [Prefix-cache audit](prefix_cache_audit.md) and the [pinned sweep](https://github.com/Benzene071106/internship-/tree/13158109/results/sweep) |
| Dry-run duration | The scored gateway arms used 30-second windows. Their verdicts serve as diagnostics only. The matched cross-check uses a fixed request count, so its arm duration varies. | The `acceptance.json` reports and `queue_manifest.json` in the dry-run folders above |
| Matched cross-check incomplete | Our client produced 491 usable TTFT samples from 512 scheduled requests. The run summary recorded an invalid workload and omitted a request failure breakdown. | `~/sweeps/night-2026-12-12-dry-run-5/crosscheck/`, our attempt's `client_summary.json` and the generated `comparison_summary.json` |
