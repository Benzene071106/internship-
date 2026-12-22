# Engine simulator

`enginesim` copies how one vLLM server schedules its work, one step at a time. F1 to F4 can ask it what happens to first-token latency when load, prompts, tenants or limits change. All outputs are MODELED.

```python
from enginesim import Engine, Request, closed_loop, quantile, simulate

results = simulate([Request(0.0, 1024, 128, "CSE"), Request(0.1, 256, 64, "AIML")], Engine(kv_tokens=443_536))
quantile((r.ttft for r in results), 0.95)
closed_loop([(204, 1024, 64)])  # 204 clients that each wait for their answer, for 240 s
```

## What it copies

- Each step gives every generating request one token, then spends the rest of the 8,192-token budget on prompts in order of arrival. Long prompts are read in chunks.
- The KV cache is counted in blocks of 16 tokens. When it is full, the request admitted last starts over. It keeps the blocks that nobody has overwritten.
- `max_num_seqs` limits how many requests run at once.

## What a step costs

Measured on one B200 with Qwen3-32B-FP8 and vLLM 0.11.1. The constants are the fields of `Engine`.

**Steps above 512 tokens are much slower when their total is not a multiple of 4.** In the 18 December logs, 5,436 tokens took 0.25 s and 5,437 took 0.80 s. Above about 6,600 tokens the gap grows: 8,019 tokens took 1.90 s, a full step of 8,192 about 0.4 s. The cause is not known. Padding steps to a multiple of 4 might speed up the real server; that is untested.

## How good it is

| Data | Used for fitting? | Median TTFT p95 error |
|---|---|---:|
| 65 cells of tiers A, C and E | No, but seen while the model was built | 3.8% (F1: 22.4%) |
| 18 December fairness logs, 8 December sweep | Yes | not a test |
| Tier F (J7) and tier G (J8) | No | not run yet, see the [plan](evidence/engine_sim_prereg.md) |

## Limits

- One GPU, one model, one vLLM version. Other settings need new constants.
- Prompt and output lengths must be known. Real outputs vary.
- Near the edge of capacity a small change in arrivals can flip the result from under a second to over a minute. Run several arrival seeds and report the spread.
- `Request.cached` saves compute but counts shared blocks once per request, so it overstates memory with a shared prefix.
