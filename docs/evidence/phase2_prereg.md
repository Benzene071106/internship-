# Phase 2 preregistration: J1 (unsupported conditions and interference) and J2 (stall detector)

Status: PREREGISTERED. Written 19 Dec 2026 on a CPU-only workspace, before any tier D cell, interference level or stall trial has been run. Each test is scored once. Failures stand. Nothing here is retuned after seeing outcomes.

Scope: one B200, one model (Qwen3-32B-FP8), vLLM 0.11.1, `max_num_seqs=2048`, `max_model_len=4096`, `max_num_batched_tokens=8192`, same launcher as the F1 clean runs. Every number the run produces is MEASURED. Predictions are MODELED from the committed lock `configs/f1_deployment_lock.json` and the historical sweep it reproduces.

## Validated region (written down before the run)

The F1 and F2 claims are validated only for prompt tokens 256 to 2048, output tokens 64 to 640, and realized c/KV 0.5 to 2.0, on the shapes already measured. Everything outside is unsupported.

## J1a: refusal outside the validated region (tier D, 10 cells)

Command: `python -m b200.f1_clean_sweep --tier D --mech ...` (see run section). The twin verdict for each cell is computed from the lock alone by `twinloop.f2_preflight.load_predictor`: `in_distribution` False means UNKNOWN.

Cells (shapes are prompt:output; the plan is fixed in `b200/f1_clean_sweep.py`, seed 47, shuffled):

| Group | Cells | What makes it unsupported |
|---|---|---|
| Shape outside the region (ratio 1.0) | 3072:256, 3584:128, 2048:1536, 512:2048, 128:128, 64:512 | prompt above 2048 or below 256, or output above 640 |
| Load outside the region | 1024:64 and 768:384 at 3.0 times KV capacity | realized c/KV above 2.0 |
| In-region controls | 2048:64 and 256:512 at 0.5 | none, historical shapes inside the sweep |

**Pass bar (frozen):** all 8 unsupported cells get UNKNOWN and both controls stay in region (not UNKNOWN). Otherwise FAIL.

This bar tests the refusal logic. It does not show that the model is wrong outside the region. As **information only, no pass or fail**, for each cell that completes, the report lists the frozen F1 point prediction, the measured client TTFT p95 and the absolute percentage error, and marks refusal "justified" where the error exceeds 30%. Cells that fail validity are reported as unmeasured and stay in the refusal count.

Known limit: the loader refuses every shape missing from the historical sweep, so shapes such as the tier C fresh shapes would also be UNKNOWN. That is conservative by design and is not a claim about accuracy.

## J1b: prefill and decode interference (4 levels, measurement)

A decode-heavy victim (128 prompt, 512 output, concurrency 32) runs beside a prefill-heavy aggressor (2048 prompt, 16 output) at aggressor concurrency 0, 4, 16 and 64, each for 30 s warmup plus 240 s measurement, seeds 47 and 48, distinct cache salts. The server must be idle before each level.

**Hypothesis (frozen):** victim TTFT p95 and victim ITL p95 do not fall as aggressor concurrency rises (each level at least 95% of the previous), and victim ITL p95 at concurrency 64 is at least 1.2 times its value at concurrency 0.
- SUPPORTED if both hold.
- NOT_SUPPORTED if valid data exist and either fails. A flat result is a finding: no measurable interference at these settings.
- INCONCLUSIVE if fewer than 3 levels are valid or the aggressor-free baseline is invalid.

No prediction is scored here. These numbers are for building an interference term later, and any such term must be validated on new cells.

## J2: stall detector (client side)

While about 64 streaming requests run, the helper pauses the server process (SIGSTOP) for 20 s three times, 40 s apart, and resumes it (SIGCONT). It only ever signals the server PID the launcher started. A SIGTERM handler resumes the server first. A 120 s control then runs at 1200 concurrent streams (about 1.04 times KV capacity at 256:128) with no stall.

**Rule (frozen):** with at least one request in flight, no chunk from any stream for more than 5 s means infrastructure failure, not contention.

**Pass bar:** all 3 stalls flagged and the control not flagged.

Known limits: a 20 s stall against a 5 s rule is an easy detection. This shows the rule separates a total stall from heavy contention. It does not show the rule works for partial failures such as a slow GPU, a single hung stream or network loss.

## Scoring

After the manifest status is COMPLETE and the `interference` and `stall` phases are `complete`:

```
python scripts/phase2_score.py <sweepdir> --json-out <sweepdir>/phase2_score.json
```

Run once. Report all three results with the raw output.

## Limits stated up front

One GPU, one model, one session. The 10 cells are too few to estimate error rates. J1a tests a rule, not accuracy. J1b is one aggressor shape and one victim shape. J2 is a total stall only. None of this is a production incident.
