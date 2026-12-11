# F1 clean confirmation preregistration

Registered 2026-12-11 before any clean confirmation data was available.

## Frozen inputs

- F1 source commit `752b904036f7faf5eac51a53cbbaf1becb523583`. Fit the locked `chunk-log-queue` specification using the pinned historical training source in its lock. Commit the resulting prediction configuration and record its calibration provenance before opening any clean measurement files.
- `configs/f1_deployment_lock.json` Git blob `52b822e1f57e7f9a55a426caef8f13e6ab81a54e`. SHA-256 of the canonical Git blob bytes (LF) is `fecfd423c22861808c4adb424d2c927704915a121fb4bcfa6bdd13b4fbee1368`.
- Use the frozen nested procedure `nested-prefill-queue-v1` and its six existing variants. The lock, variants, selection rules, client TTFT p95 APE metric, 30% median gate and knee definition are fixed.

## Acquisition grid

| Role | Input:output shapes in tokens |
|---|---|
| Historical anchors | 256:64, 256:512, 2048:64, 2048:512 |
| New confirmation shapes | 384:96, 896:192, 1536:320 |
| Target c/KV ratios for every shape | 0.25, 0.50, 0.75, 1.00, 1.25, 1.50, 2.00 |
| Repeats at every point | Three independent repeat passes, with seeds 7, 19 and 43 |

Before collecting latency, calculate each shape's KV capacity as the startup GPU KV token capacity divided by input plus output tokens. Save the startup capacity and the per-shape integer schedule. Round the 0.25 point down and the 2.00 point up, using a minimum concurrency of 1. Round intermediate targets to the nearest integer, with ties rounded up. If rounding collapses levels or the approved server settings cannot cover the planned grid, record the attempt as incomplete and retain the plan.

Use streaming closed-loop traffic with a 30-second warmup and a 240-second measurement per repeat. Run the entire grid once per seed. Use the listed shape order and ascending concurrency for seed 7, reverse both for seed 19, and use a recorded seeded permutation for seed 43. Drain between points. Hold the reviewed Qwen3-32B-FP8/B200 profile, 0.85 memory fraction, 8192-token batch budget and serving flags constant. Before acquisition, record the approved sequence limit and check it can support the planned grid without imposing a sequence ceiling below the intended KV knee.

## Idle gate and run integrity

Follow the queue's preflight on the assigned GPU UUID. Take three fresh samples five seconds apart and require at most 2,048 MiB used and at most 5% compute utilization on each sample, with both fields available. The queue-ready preflight blocks above 5% or when telemetry is unavailable. Its launcher independently polls memory every five seconds for up to 120 seconds and requires at most 2,048 MiB without `FORCE`. Record GPU samples and neighbor evidence throughout the run. Record a blocked or incomplete run if the gate or measurement integrity fails.

Archive all scheduled cells, raw client samples, metrics, drain results, commands, server limits, versions, GPU UUID, timestamps, seeds and source hashes. Evaluate integrity and completeness before revealing signed TTFT errors. If a required repeat or outcome is invalid or missing, publish the reason and mark the confirmation incomplete. Keep every acquired row in the archive.

## Score once

Score the frozen clean dataset once after it is sealed. Report both nested and locked-model APE, with the knee region separately. Apply only the two predeclared exclusions, 2048:64 at c=256 and c=384, if those rows occur. All other scheduled repeats stay in scope regardless of their error.

- **Locked model.** Use the frozen specification and its historical-only fitted coefficients. Apply it to every clean point with zero refitting, calibration or selection on clean outcomes.
- **Nested procedure.** Hold out one entire clean shape at a time, including its repeats. Fit and select using only leave-one-training-shape-out validation on the other shapes, preserving the frozen diagnostic-shape convention and tie rules. Predict the outer shape once. The outer results cannot choose a variant, parameter, cutoff or scope.
- In both readouts, pool per-repeat absolute percentage errors against client-side streaming TTFT p95. Report the median and count overall, per shape, for the three new shapes as a group, and separately for the predeclared knee region `0.5 <= c/KV <= 2.0`. Include nominal knee interval coverage where the method defines intervals and identify any unavailable measure. Apply the unchanged 30% overall median gate and 30% knee readout. Report either an incomplete result or the observed verdicts, even when the models disagree.

Clean confirmation uses separately captured data. Preserve the published 30-point report as historical evidence.
