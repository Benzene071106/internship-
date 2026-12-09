# Published F1 sweep gate review

Historical review retained below. The current candidate and production exclusions are described in [f1-generalization.md](f1-generalization.md). Use `--model legacy` to reproduce this original comparison; the default now evaluates the candidate.

## Evidence

The audit pins `13158109e3cef666a2817c5668676605a99ae36c` from the results branch. It uses Person B's existing fit and prediction methods and averages predictions from the other shapes, matching the published leave-one-shape-out method. Raw input is preserved. Shape `2048:64` at concurrency 256 and 384 is explicitly excluded pending clean repeats. The steady-state audit also excludes other beyond-KV and invalid rows before fitting or scoring.

```bash
python -m eval.f1_sweep_gate --model legacy
```

The command exits 1 if the diagnostic does not pass. The G11 placeholder of at most 30% median APE is fixed for both metrics in this diagnostic. On 25 eligible historical rows, the current implementation reproduced 65.28% throughput median APE and 43.57% client TTFT median APE. The steady-state sample differs from the original report, which also included beyond-KV points. These are offline results from a published shared-GPU sweep. They cannot establish clean hardware, open-loop, or held-out performance.

## Ownership and review

Person B owns the production F1 fitter and its published report. The exclusion in this branch applies to the offline audit. Apply the same sample-level exclusions in F1's production fit and rerun the report after clean repeats. The cross-shape regression remains open. The averaging method mixes different shape and resource scales. A model change needs an independently specified shape-conditioned method and a clean comparison with the tolerance held fixed.

Files: `eval/f1_sweep_gate.py` and `tests/test_f1_sweep_gate.py`. The branch stacks on the BurstGPT burn-rule test fix. No live DGX actions, SLO changes, protected fitter changes or freeze-path changes.

Windows full pytest: 161 passed, 1 skipped in 11.73s. The seven gate tests passed. The native promtool check was skipped because promtool was unavailable.
