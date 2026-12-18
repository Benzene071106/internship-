# F3 known-answer check on the B200 fairness flood: preregistration

Written on 18 December 2026 before any output of this check existed.

## Known answer (MEASURED)

On the B200 (Qwen3-32B-FP8, vLLM 0.11.1), capping CSE at 16 in-flight requests cut AIML end-to-end p95 by 39.6-75.2% across runs 5-7 ([evidence](dgx_fairness_distinct.md)). CSE is the cause of AIML's SLO excess in this workload.

## Frozen inputs

- Mechanism: `twinpipe.curves.fit_mechanism` on the four historical B200 sweep CSVs at commit `13158109e3cef666a2817c5668676605a99ae36c` (`results/sweep/points_*.csv`), imported with `twinpipe.b200_import.import_points`. No refit on fairness data.
- Traffic: `scripts/fairness.py::workload(flood)` arrivals for floods 100, 150 and 300 (AIML 60 req/s and CSE `flood` req/s for 2 s). Prompt 280 tokens, 128 output tokens, matching the B200 runs' 256 repeated words plus a request id.
- TTFT p95 targets: AIML 3.0 s (interactive tier in `configs/slos.yaml`), CSE 5.0 s (batch tier in the same file).
- F3 as merged: `twinloop.f3_blame.explain_replay`, unchanged.

## Single verdict

**PASS** only if, at every flood, F3 returns status `MODELED`, confidence `OK`, and CSE's share is larger than AIML's. **INCONCLUSIVE** if modeled excess is zero at every flood. **FAIL** otherwise.

## Diagnostics only (no effect on the verdict)

- CSE share of excess against CSE share of requests.
- Symmetric 3.0 s targets for both groups.
- Prompt length 512 tokens.

## Known limitation

CSE offers more requests than AIML at every flood. A request-count heuristic would also blame CSE, so a PASS shows F3 points the right way on real B200 curves. It does not show that F3 adds information beyond counting.
