# Quick calibration for a second model: cause of the FAIL, repair, and plan of a new test

Written on 28 December 2026, before any cell of this test was measured. Predictions are MODELED, collected values will be MEASURED. Scored once.

## The FAIL stays

[The second run](second_model_repeat_prereg.md) (commit `720c4f5`, 18 cells, no failed request) gave two verdicts, in [`second_model_repeat_result.json`](second_model_repeat_result.json):

| Predictions from | Fixed clients | Random arrivals | Verdict |
|---|---:|---:|---|
| frozen constants | 1.7% (limit 10%) | 16.0% (limit 20%) | PASS |
| short calibration | 27.4% (limit 15%) | 32.8% (limit 20%) | **FAIL** |

## The cause

The probes were right about the cost that J4 had assumed: 1.54e-7 s per token of context, and the frozen value is 1.46e-7. One other cost was wrong, `decode_s`, the extra cost of each generating request in a step that reads a prompt: 77 microseconds, and the frozen value is 3.6.

The probe measures the first token of a prompt that is read beside up to 384 generating requests. That token comes out together with one token of each of the others, and all of them have to be sent and received. The fit took this time for work of the step. In the simulator it then slowed down every step, and with 1,900 clients that is a lot. Likely, not proven: the time to send was not measured apart.

## The repair

A generating request has the same work of its own in both kinds of step. Its cost in a step without prompts is measured cleanly, 35 microseconds with everything. The cost per token already holds 16 of them, so `decode_s` is the rest, 18 microseconds. No constant is set by hand, no probe is added, and the frozen constants stay as they are. The code is `without_delay` in `scripts/second_model.py`.

| Median error on cells seen before | Limit | Short calibration | Repaired |
|---|---:|---:|---:|
| J4, 12 cells with fixed clients | 15% | 15.8% | 6.2% |
| Second run, 12 cells with fixed clients | 15% | 27.4% | 8.0% |
| Second run, 6 cells with random arrivals | 20% | 32.8% | 13.1% |

**This is not a proof.** The repair was chosen after a look at these cells, among several values for this cost. Leaving the measured excess out entirely gave 2.7% and 20.4% on the second run.

## The run

As in the second run: Qwen3-30B-A3B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`, the KV cache within 2% of 1,216,304 tokens. About 75 minutes: 52 of cells by the simulator, about 10 of calibration, and the start.

1. **Calibration**, measured again from nothing. The predictions are written to `calibration.json` before the first cell.
2. **Test:** 12 new cells of 240 s, drawn once with seed 97. Six shapes, each with one number of clients and one rate of random arrivals. The 16 shapes used before are left out.

A cell in which a request fails by itself counts as an error of 100% and is not repeated. If someone else comes to the GPU, the run stops and later goes on.

## Verdict, with the marks of the FAIL

**quick: PASS if the median error is at most 15% with fixed clients and at most 20% with random arrivals.** Both must hold. The frozen constants, the short calibration without the repair and J4's constants are shown next to it, without a verdict.

**What I expect.** Fixed clients: PASS is likely. Random arrivals: open, about even. There are only six cells, and two of them (640/114 and 1699/418) lie at the edge of overload, where a small error decides between half a second and many.

## Predictions with the probes of the second run

The verdict uses the probes of the new run, so these values will move a little.

| Prompt | Output | Load | Clients or requests/s | TTFT p95 (s) |
|---:|---:|---|---:|---:|
| 532 | 410 | clients | 1531 | 18.75 |
| 532 | 410 | random | 29.27 | 112.42 |
| 640 | 114 | clients | 1946 | 29.30 |
| 640 | 114 | random | 35.14 | 0.50 |
| 799 | 301 | clients | 1007 | 14.77 |
| 799 | 301 | random | 10.06 | 0.07 |
| 1456 | 240 | clients | 559 | 12.88 |
| 1456 | 240 | random | 5.68 | 0.08 |
| 1628 | 110 | clients | 541 | 12.86 |
| 1628 | 110 | random | 6.89 | 0.10 |
| 1699 | 418 | clients | 680 | 27.47 |
| 1699 | 418 | random | 8.97 | 0.65 |

## Command

```bash
bash scripts/second_model.sh --quick --out DIR            # on a quiet GPU, ops venv active
bash scripts/second_model.sh --quick --out DIR --resume   # after PAUSED
```

`DIR/result.json` holds the verdict under `quick`, so there is no other scoring command.

## Limits

One second model, from the same family as the first and also in FP8. A PASS means that ten minutes of probes were enough for this model, not for every model.
