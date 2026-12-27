# Phase 2 GPU queue (plan, not yet run)

Status: PLAN. Nothing here has been run. Every job below needs a preregistration file committed before its first cell is scored. Failures stand.

Date written: 19 Dec 2026, 14:05 IST. The one-run job (`onerun-20f4408`) holds the B200 until about 15:45 IST. Nothing in this queue touches the DGX before that run is MANIFEST COMPLETE.

## What needs a GPU, and what does not

| Phase 2 ID | Needs B200? | Where it goes |
|---|---|---|
| 2.1 F1 independent confirmation | Yes (already running, tier C) | One-run score |
| 2.2 fresh shapes | Yes (running, tier C) | One-run score |
| 2.3 other LLM architecture | Yes, plus weights on the DGX | J4 (next session) |
| 2.4 other GPU architecture | **No access.** Only one B200 | Blocked. Needs another GPU slot. State as a limit. |
| 2.5 KV saturation, 2.6 prefill/decode interference | Yes | J1 |
| 2.7, 2.8 better predictions, calibrated intervals | CPU, using J1 and tier C data | After J1 |
| 2.9 unsupported conditions | Yes (needs truth outside the validated region) | J1 |
| 2.10 to 2.12 F2 calibration, false alarms, breach recall | Scored on tier C (running); revised rule needs new data | J5 (conditional) |
| 2.13 PASS/RISKY/BLOCK/UNKNOWN | Yes, same cells as J1 | J1 |
| 2.14 to 2.17 multi-tenant simulation, comparison, approval, rollback | **No.** Software | Codex task, CPU |
| 2.18, 2.19 F3 v3, interference matrices | Yes (running) | One-run score |
| 2.20 to 2.22, 2.24, 2.25 counterfactuals, baselines, confidence, reports | CPU on existing coalition data | After scoring |
| 2.21 attribution vs simple baselines | CPU, scored on the v3 coalitions file | After scoring |
| 2.23 contention vs infrastructure failure | Yes, small | J2 |
| 2.26 to 2.34 F4 | Yes, to get MEASURED latency labels | J3 |
| 2.35 to 2.42 lifecycle (registry, drift, shadow mode, audit, Studio) | **No.** Software | Codex task, CPU |

Roughly half of Phase 2 is plain software and needs no GPU. Only J1 to J5 use the B200.

## Hard limits to say out loud

- One GPU, one model, one session. Every Phase 2 claim stays "on this B200 with Qwen3-32B-FP8" until 2.3 and 2.4 are done. 2.4 cannot be done here.
- F4 has no real serving time series. The DGX serves no tenants. J3 replays a real public arrival trace (BurstGPT) at compressed time against real vLLM, so the latency labels are MEASURED but the arrivals are replayed, not live. It is not a production incident record.
- A result tuned after seeing its own scores is not validation. A revised rule gets new data and a new preregistration (J5), and the earlier failure is reported.

## Queue, in priority order

All jobs use the existing launcher pattern (`b200/f1_clean_sweep.py`, clean tree, HEAD equal to origin/main, `max_num_seqs=2048`, idle gates: at most 2048 MiB used and below 30% utilisation on 3 samples 5 s apart). Never FORCE. Never loosen the gates. Stop only processes we started, by PID.

### J0 score the one-run job (CPU, about 15 min, right after COMPLETE)

Commands are frozen in `docs/evidence/one_run_prereg.md`. Score once. Report F1 second confirmation, F2 conditions, F3 v3. This decides which of J1 to J5 run.

### J1 unsupported-condition refusal and mechanism cells (GPU, about 70 min, attended window 15:50 to 17:30)

Purpose: 2.5, 2.6, 2.9, 2.13. Built and preregistered in `docs/evidence/phase2_prereg.md` (not yet run).

- Tier D, **10 cells** (`--tier D`): 6 shapes outside the validated region, 2 in-region shapes at 3.0 times KV capacity, and 2 historical in-region controls. Bar: the twin says UNKNOWN for all 8 unsupported cells and keeps both controls in region. This tests the refusal rule. The frozen model's error on those cells is reported for information only.
- **Interference measurement (4 levels)**: a decode-heavy victim beside a prefill-heavy aggressor at aggressor concurrency 0, 4, 16, 64. No prediction is scored; the hypothesis is monotone and at least 1.2 times the ITL p95 at the top level.
- Prefix-cache cells were dropped: the collector marks any prefix-cache hit invalid by design.

### J2 controlled stall: contention versus failure (GPU, about 15 min, same server, `--mech`)

Purpose: 2.23. Client-side rule: requests in flight and no chunk from any stream for more than 5 s means infrastructure failure. Three 20 s SIGSTOP/SIGCONT pauses of our own server PID, plus a 120 s no-stall control at about 1.04 times KV capacity. Bar: 3 of 3 flagged and the control not flagged. A total stall is an easy case; partial failures are not covered.

### J3 F4 measured-label replay (GPU, about 2 to 3 h, unattended lane after 17:30)

Purpose: 2.26 to 2.34.

- Replay BurstGPT arrivals from the FIT window only (`configs/burstgpt_split.yaml`, `fit: [0, 4060800]`) against real vLLM, with a time-compression factor that keeps realized c/KV at or below 1.0 at the busiest minute. The factor is computed on CPU from the trace and recorded in the preregistration before launch.
- Output: measured per-60-second TTFT p99 per group. This replaces the formula-generated labels in `docs/f4_v2_results.md`.
- Split chronologically inside the replay: first 70% fit, last 30% validate. Compare against two statistical baselines (persistence and a seasonal-naive forecast) on ROC-AUC. Pass bar from the plan: ROC-AUC at least 0.80 and better than both baselines. Otherwise F4 stays a negative result.
- The sealed held-out partition (`heldout: [4060800, null]`) is not touched until a forecasting rule has been frozen on the fit window. Then it is replayed and scored once.
- Honest limit: compressed replay tests forecasting on real arrival patterns with measured latency. It does not show lead time on real incidents.

### J4 other model architecture (GPU, next session)

Purpose: 2.3. Needs weights of a different architecture (a mixture-of-experts or a different family) available offline on the DGX. Qwen3.8-27B is the same family and does not answer the question. Fit the F1 constants on a small sweep, then validate on separate fresh cells. Not before the weights are checked on the DGX.

### J5 F2 re-test, conditional (GPU, about 2 h)

Run only if the one-run F2 verdict fails or is inconclusive. Tier "E": 25 new shapes with a new seed. A revised F2 rule is written, committed and frozen before launch. The earlier F2 failure is kept in the results table.

## Timeline for 19 Dec

| Time (IST) | Step |
|---|---|
| now to 15:45 | Build and test tier D, UNKNOWN verdict, J1 and J2 scorers, and the preregistration, on CPU. Merge to main. DGX untouched. |
| about 15:45 | One-run manifest COMPLETE. Check `status`, `f3` phase, `max_num_seqs`. |
| 15:45 to 16:00 | J0: score once, post the verdicts. |
| 16:00 to 17:30 | J1, then J2 on a fresh clean server. Idle gates first. |
| after 17:30 | J3 launched and left unattended, only if the GPU gates pass and the J3 preregistration is merged. |

If the one-run job finishes late, J1 is trimmed (fewer unsupported-condition cells) before J2 is dropped. J3 can slip to tomorrow.

## Built for J1 and J2 (CPU side, tested)

`--tier D`, `--mech`, `scripts/phase2_interference.py`, `scripts/stall_probe.py`, `scripts/phase2_score.py`, `tests/test_phase2_j1_j2.py`, `docs/evidence/phase2_prereg.md`. Still to build: the J3 preregistration and a CPU pre-scan that picks the time-compression factor.

## Launch command for J1 and J2 (after the one-run job is COMPLETE and scored)

From `~/f3-run`, after checking out the merged main commit detached with a clean tree:

```
source ~/venvs/ops/bin/activate && (ulimit -n 65536 && nohup setsid python3 -m b200.f1_clean_sweep --tier D --mech --gpu-index 0 --port 8000 --max-seqs 2048 --allocation dgx-labuser-AI-31-20261219-phase2 --out ~/sweeps/phase2-<sha> > ~/phase2.log 2>&1 < /dev/null &)
```

Idle gates are enforced by the launcher. Never FORCE.
