# Benchmark comparison review

- G2/G4: repeat aggregates exclude invalid attempts and record eligible trial count, spread and instability. Three eligible trials are required to assign stability.
- G5: closed-loop comparison checks request throughput and client TTFT p95 relative to vLLM at the published 10% and 15% gates. Failures are recorded before the queue continues.
- G6: comparisons and repeat p95s with insufficient window samples report low n. The acceptance and other reports still need the same sample rule.
- Evidence: commit `115e04d`. Windows `pytest -q`: `131 passed, 1 skipped in 12.88s`. Five new cases x 20: `100 passed, 11 deselected in 0.12s`. Native field names checked in [vLLM 0.11.1 benchmark source](https://github.com/vllm-project/vllm/blob/v0.11.1/vllm/benchmarks/serve.py).
- Scope: `b200/night_queue.py` and `tests/test_night_queue.py`. The native count-based workload and the timed workload still need a matched hardware comparison. No threshold has been fitted to observed hardware results.
