# Decisions

- Live Git history supersedes the v2 state snapshot. The reviewed T1/T2 branches are already merged at 364b708. T4 remains on a review branch.
- T3 uses the v2 ASCII hyphen requirement. The older scheduled em-dash instruction is superseded.
- Benchmark gates stay fixed. Hardware-dependent evidence requires a Harshit-run DGX job. No new dependencies.
- G10 v2 controls the acceptance boundary. The previous implementation accepted 5 ms exactly and one-sided relative changes. The v2 wording is strict below 5 ms and within 2% in either direction. Numerical limits are unchanged. Keep raw results when a failed control makes acceptance inconclusive.
- T9: a same-configuration refit changes the model revision ID while preserving the T5 mechanism fingerprint. A changed serving configuration must take the compatibility guard and requires its own calibration evidence. The shadow margin measures an absolute reduction in median TTFT APE, with a non-regression check per affected shape.

## 2026-12-09 13:05 IST shared-GPU update

- **Observed by Harshit**. The B200 was used intermittently by another tenant, with our processes inactive apart from zombies. Reported samples (IST): 12:40 101,935 MiB and 98%; 12:45 6.9 GB and 70-78%; 12:57 24.7 GB and 98%; 13:01 0 MiB and 0%. The prior night's `gpu_monitor.log` reportedly shows a second job from 12:33 to 12:43 UTC. Exclude the published 2048:64 c=256 and c=384 rows from F1 fits pending clean repeats. Mark the other published rows measured on a shared GPU.
- **Observed by Harshit and checked in the laptop code**. `b200/night_queue.py` and `b200/publish_results.py` hardcode `origin`. The DGX `origin` was a Ranveer-9449 fork whose main lacked `c999da3`. Harshit renamed remotes so `origin` points to Benzene071106/internship-. No code or publication was changed on the DGX.
- **Operator samples and reviewed code**. Busy compute can accompany low GPU memory. The current preflight guards memory only. Require both memory and utilization to be idle before launch and retain neighbour-load evidence during measurement.
- **Observed by Harshit**. The shared checkout was switched to `b/slos` mid-session. The operator planned a detached worktree at the then-reviewed commit. For any launch, derive the detached worktree from Harshit's explicit queue-ready message.
- **Operator status at 13:05 IST**. No queue ran and no real benchmark data was produced on 9 December as of this update.
