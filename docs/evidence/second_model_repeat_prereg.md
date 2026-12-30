# The twin on a second model: plan for the second run

Written on 28 December 2026, before any cell of this run was measured. Predictions are MODELED, collected values will be MEASURED. Scored once.

## The first run failed, and that verdict stays

[The first run](second_model_prereg.md) (commit `8d51679`, seed 83) ended with **FAIL**. In 9 of its 18 cells a request failed, 7 times with `ServerDisconnectedError`, and by its plan such a cell counts as an error of 100%. The result is reported next to this one, and next to [J4's FAIL](model_sweep_prereg.md).

Three faults of our load client were found:

1. **Old connections were used again.** vLLM closes a connection that was idle for 5 seconds. A request that is sent on it at that moment fails. With a stand-in server and a client that was busy for one second, all of 300 requests failed this way, and none with a new connection for each request. This is the likely cause of those 7 on the DGX, not a proven one.
2. **A failed cell went on in the background.** After the first failed request, the other clients of the cell kept sending while the next cell was measured. So the cells of the first run that look good may be disturbed too. They are not used here, neither for a fit nor as evidence.
3. **An answer without visible text counted as a failure.** This stopped the other 2 cells (`completion stream contained no generated text`). We send random token ids and ask for a fixed number of tokens, so now and then all tokens of an answer have no text, for example special tokens. vLLM had answered. The first plan's client already accepted this for answers of one token, but not for longer ones.

Now a token counts when vLLM sends it, with or without text, and an answer fails if it does not hold the asked number of tokens. If the first token of an answer has no text, its TTFT is now earlier than the old client would say. Each request has its own connection. When a request fails, the rest of its cell is stopped, and the next cell starts 15 seconds later.

When this plan was written, its author knew which cells had failed and their errors, but no measured latency and no prediction error of the first run.

## The run

The same as [the first plan](second_model_prereg.md), except for the client and the cells: Qwen3-30B-A3B-FP8, vLLM 0.11.1, one B200, `max_num_seqs=2048`, the KV cache within 2% of 1,216,304 tokens. About 1 h 45 min: 80 minutes of cells by the simulator, about 10 of calibration, and the start.

- **Frozen constants:** unchanged, [`configs/engine_qwen3_30b_a3b.json`](../../configs/engine_qwen3_30b_a3b.json).
- **Short calibration:** measured again in this run, from nothing else.
- **Test:** 18 new cells of 240 s, drawn once with seed 89 by the same rule. The four shapes of J4 and the six of the first run are left out.
- A cell in which a request fails by itself still counts as an error of 100% and is not repeated.

## Two verdicts, the same marks

| Predictions from | PASS if the median error is at most |
|---|---|
| **frozen** (main verdict) | 10% with fixed clients and 20% with random arrivals |
| **short** | 15% with fixed clients and 20% with random arrivals |

J4's old constants are shown next to them, without a verdict.

**What I expect.** Fixed clients more likely pass than fail. Random arrivals are open: three of the six cells answer in 0.06 to 0.15 s, where a few milliseconds outside the simulator count as a large error, and the other three are overloaded, where small errors grow. Two of the twelve cells with fixed clients (1559/350 with 634 and 639) are almost the same, as the seed drew them, so they count like one.

## Predictions, frozen constants

| Prompt | Output | Load | Clients or requests/s | TTFT p95 (s) |
|---:|---:|---|---:|---:|
| 440 | 259 | clients | 1738 | 13.86 |
| 440 | 259 | clients | 1862 | 16.01 |
| 440 | 259 | random | 42.63 | 100.35 |
| 493 | 167 | clients | 1747 | 15.29 |
| 493 | 167 | clients | 1913 | 18.52 |
| 493 | 167 | random | 31.13 | 0.10 |
| 840 | 65 | clients | 770 | 4.58 |
| 840 | 65 | clients | 1654 | 25.88 |
| 840 | 65 | random | 45.94 | 22.96 |
| 978 | 603 | clients | 420 | 4.64 |
| 978 | 603 | clients | 928 | 20.01 |
| 978 | 603 | random | 5.02 | 0.06 |
| 1437 | 143 | clients | 601 | 12.23 |
| 1437 | 143 | clients | 1047 | 35.16 |
| 1437 | 143 | random | 13.91 | 0.15 |
| 1559 | 350 | clients | 634 | 18.68 |
| 1559 | 350 | clients | 639 | 18.68 |
| 1559 | 350 | random | 15.41 | 92.91 |

## Commands

```bash
bash scripts/second_model.sh --out DIR            # on a quiet GPU, ops venv active
bash scripts/second_model.sh --out DIR --resume   # after PAUSED
```

`DIR/result.json` appears when all cells are measured. It holds both verdicts, so there is no other scoring command.

## Limits

One more model, not every model. Both are from the Qwen3 family and in FP8. One GPU, one server setting, fixed lengths, one kind of request at a time.
