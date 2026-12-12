# F1 clean confirmation preregistration

Amended on 11 December 2026 before any clean confirmation outcomes were available.

## Frozen inputs

- F1 source commit `752b904036f7faf5eac51a53cbbaf1becb523583`. Fit the locked `chunk-log-queue` specification using the historical training source recorded in the lock. Record the fitted prediction configuration and calibration provenance before opening any clean outcomes.
- `configs/f1_deployment_lock.json` Git blob `52b822e1f57e7f9a55a426caef8f13e6ab81a54e`. SHA-256 of the canonical Git blob bytes is `fecfd423c22861808c4adb424d2c927704915a121fb4bcfa6bdd13b4fbee1368`.
- The frozen nested procedure `nested-prefill-queue-v1` and its six variants remain available for diagnostics.

## Acquisition tiers

| Tier | Shapes | Target c/KV | Seeds | Planned measurement and warmup |
|---|---|---|---|---|
| A, required | 384:96, 896:192, 1536:320 | 0.5, 0.75, 1.0, 1.5, 2.0 | 7, 19 | 30 cells, approximately 2 h 15 min |
| B, optional | Historical anchors 256:64, 256:512, 2048:64, 2048:512; and third repeats of the new shapes | Same five ratios | Anchors: 7, 19, 43; new shapes: 43 only | Separate continuation after Tier A |

Finish Tier A first. Run Tier B only when the GPU remains available without neighbour load. Renew the idle check before any separate launcher and retain same-window evidence. Optional Tier B observations are diagnostic and do not enter the Tier A verdict.

Derive KV capacity by shape from the actual startup log's GPU KV token count divided by input plus output tokens. Save the count and schedule. Round intermediate levels to the nearest positive integer with ties rounded up and the 2.0 target up. Compute knee membership from the realized c/KV ratio, so rounding can place endpoint cells outside the knee while they still count in the overall pool. If rounding collapses levels or the approved server limit cannot cover the grid, mark it incomplete before acquisition.

Use streaming closed-loop traffic, 30 seconds warmup and 240 seconds measurement per cell. Follow the listed shape order and ascending concurrency for seed 7, reverse both for seed 19, and use a recorded seeded permutation for seed 43. Drain between cells. Keep the reviewed Qwen3-32B-FP8/B200 settings, 0.85 GPU memory fraction and 8192-token batch budget. Approve the server sequence limit before launch and verify it covers every planned cell using the actual startup capacity.

## Idle gate and integrity

On the assigned GPU, take three fresh samples five seconds apart. Every sample must show **memory ≤954 MiB and utilization <5%**, with both fields available. This is the clean-confirmation gate. The shell launcher's independent 2048 MiB ceiling does not qualify a run. Preserve same-window GPU and neighbour evidence.

Archive every cell with raw client samples, metrics, before/after drain, exact command, server limits, versions, GPU UUID, timestamps, seeds and source hashes. Check integrity and completeness before loading observations for scoring. If any Tier A cell is missing, invalid or incomplete, the run is **INCOMPLETE and nothing is scored**. A partial acquisition is eligible only when all 30 Tier A cells are complete. Missing optional Tier B cells never invalidate Tier A.

## Single confirmation verdict

**F1 PASSES only if the locked chunk-log-queue model's median client TTFT p95 APE is ≤30% over the pooled new-shape points AND ≤30% in the knee region (0.5 ≤ c/KV ≤ 2.0). The nested-procedure number is diagnostic only.**

Score the frozen prediction configuration once against sealed eligible Tier A rows, with zero refitting, calibration or selection on clean outcomes. Pool per-cell APEs across the three new shapes and report both counts and medians. The two historical suspect points (2048:64 at c=256 and c=384) remain excluded from fitting and scoring. Keep all acquired raw rows in the archive. If either median exceeds 30%, record FAIL. Report the separate nested result and interval coverage as diagnostics when available. Preserve the published historical report.
