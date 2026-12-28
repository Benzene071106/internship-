# The twin on a second model: plan for the repeat of J4

> Run on the DGX from commit `8d51679`: **FAIL**, with failed requests in 9 of 18 cells. Our load client had three faults, see [the plan of the second run](second_model_repeat_prereg.md). The text below is as it was before the run.

Written on 26 December 2026, before any cell of this test was run. Predictions are MODELED, collected values will be MEASURED. Scored once. [J4's verdict](model_sweep_prereg.md) stays FAIL and is reported next to this one.

## What went wrong in J4

J4 measured step times of `Qwen/Qwen3-30B-A3B-FP8` for ten minutes and then predicted 12 cells. The median TTFT p95 error was 27.2%, limit 15%. It was **not** missing calibration: with the constants of Qwen3-32B the error was 333%. Every prediction was too slow, by 16% to 71%.

One cost was assumed and not measured: how much slower a step that reads a prompt gets for each token of context that other requests hold beside it (`decode_context_s`). J4 scaled it from Qwen3-32B. Changing only this constant, to 0.62 times the assumed one, explains most of the miss:

| On J4's 12 cells | Median error | Largest error |
|---|---:|---:|
| J4's constants | 27.2% | 71% |
| `decode_context_s` set on these cells | 3.1% | 26% |
| the same, each shape predicted with the value from the other three | 3.1% | 26% |

**This is a fit to data we had seen, not a proof.** No other single constant that J4 left unmeasured moves the cells that much. The second assumed value, a much larger penalty for unaligned steps above 6,600 tokens (`slow_token_s`), was dropped, because nothing was measured for it on this model. The largest errors are at half load, where the p95 lies on the steep opening burst.

The constants are in [`configs/engine_qwen3_30b_a3b.json`](../../configs/engine_qwen3_30b_a3b.json).

## The run

vLLM 0.11.1, one B200, `max_num_seqs=2048`, about 1 h 40 min: 77 minutes of cells by the simulator, about 10 of calibration, and the start.

1. **Calibration.** J4's probes, and new ones: single prompts of about 512 and 2,048 tokens are read while 128 or 384 requests generate. That measures the cost that J4 assumed. The script fits the constants, and writes its predictions to `calibration.json` before the first cell.
2. **Test.** 18 new cells of 240 s: six shapes drawn with seed 83, each with two numbers of clients (0.5 to 1.0 and 1.0 to 1.5 times the KV cache) and one rate of random arrivals (0.3 to 1.1 times the highest simulated rate). J4's four shapes are left out.

The KV cache must be within 2% of J4's 1,216,304 tokens. If someone else comes to the GPU, the run stops and later goes on. The cell in progress and anything that ended in the 15 seconds before are measured again. A cell in which a request fails by itself counts as an error of 100% and is not repeated.

## Two questions, two verdicts

| Predictions from | Question | PASS if the median error is at most |
|---|---|---|
| **frozen**: the constants above, in the table below | Is the twin now calibrated for this model? | 10% with fixed clients and 20% with random arrivals, the limits of [J7 and J8](engine_sim_prereg.md) |
| **short**: only the calibration of this run | Is a short calibration enough for the next model? | 15% with fixed clients, J4's limit, and 20% with random arrivals |

The first is the main verdict. J4's old constants are shown next to them, without a verdict.

**What I expect.** With fixed clients, both more likely pass than fail. Random arrivals are open: three of the six cells answer in about 0.1 s, where a few milliseconds outside the simulator count as a large error, and others lie near the start of overload, where small errors grow. If they fail, the twin of this model may be used for a fixed number of clients only.

## Predictions, frozen constants

| Prompt | Output | Load | Clients or requests/s | TTFT p95 (s) |
|---:|---:|---|---:|---:|
| 689 | 240 | clients | 777 | 5.54 |
| 689 | 240 | clients | 1919 | 34.86 |
| 689 | 240 | random | 27.04 | 25.28 |
| 810 | 94 | clients | 1199 | 14.55 |
| 810 | 94 | clients | 1359 | 18.48 |
| 810 | 94 | random | 25.41 | 0.10 |
| 822 | 555 | clients | 705 | 8.83 |
| 822 | 555 | clients | 1025 | 17.21 |
| 822 | 555 | random | 7.16 | 0.06 |
| 881 | 460 | clients | 494 | 4.82 |
| 881 | 460 | clients | 1079 | 20.28 |
| 881 | 460 | random | 14.17 | 1.13 |
| 1140 | 99 | clients | 642 | 8.02 |
| 1140 | 99 | clients | 1384 | 33.71 |
| 1140 | 99 | random | 9.7 | 0.08 |
| 1494 | 191 | clients | 587 | 13.36 |
| 1494 | 191 | clients | 1047 | 42.96 |
| 1494 | 191 | random | 15.5 | 0.24 |

## Commands

```bash
bash scripts/second_model.sh --out ~/sweeps/holiday-second-model            # on a quiet GPU, ops venv active
bash scripts/second_model.sh --out ~/sweeps/holiday-second-model --resume   # after PAUSED
```

`result.json` appears when all cells are measured. It holds both verdicts.

## Limits

One more model, not every model. Both are from the Qwen3 family and in FP8. One GPU, one server setting, fixed lengths, one kind of request at a time.
