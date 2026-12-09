# Decisions

- Live Git history supersedes the v2 state snapshot. The reviewed T1/T2 branches are already merged at 364b708. T4 remains on a review branch.
- T3 uses the v2 ASCII hyphen requirement. The older scheduled em-dash instruction is superseded.
- Benchmark gates stay fixed. Hardware-dependent evidence requires a Harshit-run DGX job. No new dependencies.
- G10 v2 controls the acceptance boundary. The previous implementation accepted 5 ms exactly and one-sided relative changes. The v2 wording is strict below 5 ms and within 2% in either direction. Numerical limits are unchanged. Keep raw results when a failed control makes acceptance inconclusive.
- T9: a same-configuration refit changes the model revision ID while preserving the T5 mechanism fingerprint. A changed serving configuration must take the compatibility guard and requires its own calibration evidence. The shadow margin measures an absolute reduction in median TTFT APE, with a non-regression check per affected shape.
