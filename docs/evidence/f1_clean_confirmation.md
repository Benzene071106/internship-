# F1 clean confirmation on the B200: result

**Verdict: PASS** under the [preregistered rule](../f1_clean_confirmation_protocol.md), scored once on 19 December 2026. Client TTFT p95 is MEASURED. F1 predictions are MODELED by the frozen lock, with no refitting.

| Statistic | Median APE | Cells | Bar |
|---|---:|---:|---|
| Pooled, three new shapes | 15.38% | 30 | at most 30% |
| Knee region (realized c/KV 0.5 to 2.0) | 12.67% | 20 | at most 30% |

Per shape median APE: p1536_o320 12.67%, p896_o192 25.90%, p384_o96 27.81%. Compare the historical inner selection statistic of 35.7% in the [lock](../../configs/f1_deployment_lock.json).

## What was run

- Tier A of the [clean confirmation protocol](../f1_clean_confirmation_protocol.md): 3 new shapes (384:96, 896:192, 1536:320), 5 c/KV levels, seeds 7 and 19. Qwen3-32B-FP8 on vLLM, one B200, commit `c069e8c`, 2048 sequence limit, startup KV capacity 443,536 tokens. 18:11 to 20:47 IST on 18 December 2026.
- Distinct prompts per request; peak prefix-cache hit 0.2%; 30 unique cache salts; one server attempt.
- Scorer: `scripts/f1_clean_score.py` at `c85402362ee4`, committed before any clean outcome was read. It rebuilds the lock from the historical sweep at `13158109`, fails if the lock differs, then applies the locked model to the 30 cells.

## Integrity and one recovery

`collect()` crashed in cleanup after the last cell (the vLLM launcher outlived a 25 s SIGTERM wait, then `GridManifest.functional` raised `AttributeError`), so the manifest stayed `INCOMPLETE`. A read-only audit found all cells complete with files present, drains true, 1872 GPU samples (longest gap 6 s) and one constant compute-app PID. The manifest was then set to `COMPLETE` with a `recovery` field; the crash-state copy is kept. The first attempt (17:16 IST) failed earlier on the shell open-files limit and is excluded. Fix: PR 160.

| File on the DGX (not committed) | sha256 |
|---|---|
| f1_clean_score.json | d935af7aab75ac70a10363c6d30a8a9cccd2607fed305fc7854ce70c4508e12e |
| f1_grid_manifest.crash.json | 9bbe501af3b386135afe75224e10ce47107bb5d3b0f00641002b62003aa2f462 |
| f1_grid_manifest.json (finalized) | 20926f08e8ae6f3581fa1ffe025bac8724820cef99e0397eee5c02c553a58e15 |

## Every scored cell

APE is absolute percentage error of predicted against measured client TTFT p95. Values are rounded copies of the DGX file ([JSON](f1_clean_confirmation.json)).

| Shape | Concurrency | c/KV | Measured p95 s | Predicted p95 s | APE |
|---|---:|---:|---:|---:|---:|
| p1536_o320 | 119 | 0.498 | 6.8706 | 9.1218 | 32.8% |
| p1536_o320 | 119 | 0.498 | 6.9074 | 9.1218 | 32.1% |
| p1536_o320 | 179 | 0.749 | 11.9970 | 12.5887 | 4.9% |
| p1536_o320 | 179 | 0.749 | 11.9562 | 12.5887 | 5.3% |
| p1536_o320 | 239 | 1.000 | 18.1733 | 15.8568 | 12.8% |
| p1536_o320 | 239 | 1.000 | 18.1406 | 15.8568 | 12.6% |
| p1536_o320 | 358 | 1.498 | 50.5877 | 42.8811 | 15.2% |
| p1536_o320 | 358 | 1.498 | 50.7573 | 42.8811 | 15.5% |
| p1536_o320 | 478 | 2.000 | 64.9815 | 70.1326 | 7.9% |
| p1536_o320 | 478 | 2.000 | 64.8728 | 70.1326 | 8.1% |
| p384_o96 | 462 | 0.500 | 6.1193 | 9.8294 | 60.6% |
| p384_o96 | 462 | 0.500 | 6.0625 | 9.8294 | 62.1% |
| p384_o96 | 693 | 0.750 | 10.6567 | 13.5305 | 27.0% |
| p384_o96 | 693 | 0.750 | 10.5163 | 13.5305 | 28.7% |
| p384_o96 | 924 | 1.000 | 17.8908 | 17.0160 | 4.9% |
| p384_o96 | 924 | 1.000 | 17.7996 | 17.0160 | 4.4% |
| p384_o96 | 1386 | 1.500 | 41.3548 | 47.4779 | 14.8% |
| p384_o96 | 1386 | 1.500 | 43.1141 | 47.4779 | 10.1% |
| p384_o96 | 1849 | 2.001 | 58.3198 | 78.0075 | 33.8% |
| p384_o96 | 1849 | 2.001 | 56.5904 | 78.0075 | 37.9% |
| p896_o192 | 204 | 0.500 | 3.9686 | 9.4253 | 137.5% |
| p896_o192 | 204 | 0.500 | 3.9830 | 9.4253 | 136.6% |
| p896_o192 | 306 | 0.751 | 10.0787 | 12.9786 | 28.8% |
| p896_o192 | 306 | 0.751 | 10.0522 | 12.9786 | 29.1% |
| p896_o192 | 408 | 1.001 | 16.0809 | 16.3609 | 1.7% |
| p896_o192 | 408 | 1.001 | 16.0894 | 16.3609 | 1.7% |
| p896_o192 | 611 | 1.499 | 44.0822 | 44.5647 | 1.1% |
| p896_o192 | 611 | 1.499 | 44.1075 | 44.5647 | 1.0% |
| p896_o192 | 816 | 2.002 | 57.9371 | 73.0463 | 26.1% |
| p896_o192 | 816 | 2.002 | 58.1054 | 73.0463 | 25.7% |

## What the numbers do not say

- Eight cells exceed 30% error and four exceed 50%. All of the large errors are over-predictions: at c/KV 0.5 the model predicted 32% to 137% too high, and at c/KV 2.0 it was 8% to 38% too high. The median passes because the middle of the grid is accurate.
- The knee rule uses realized c/KV, so the cells just below 0.5 and just above 2.0 count in the pooled median but not in the knee median. That is the preregistered rule, not a post-hoc choice.
- The two seeds per cell are repeats, not independent shapes. Two shapes (896:192 and 384:96) sit within a few points of the bar.
- One GPU, one model, one vLLM configuration. This does not show the model transfers to other hardware, models or servers.
