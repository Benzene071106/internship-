# F3 v4 known-answer cases (J6): preregistration

Written on 23 December 2026 (IST), before any case below was measured. The [v1](f3_interference_result.md) FAIL, the [v2](f3_interference_v2_result.md) PASS and the v3 FAIL stand. This is a new method with its own test. It is scored once.

## Why v1 and v3 failed

The old model read each request's TTFT from curves measured with a constant number of users. In a burst, TTFT is the time to read every prompt that arrived earlier, so it keeps growing with the burst while the curve flattens. Replaying the same arrivals on the step-by-step server model (`enginesim`) gives:

| Run | Flood | AIML rise from CSE, measured (s) | Old model / measured | v4 model / measured |
|---|---:|---:|---:|---:|
| v1, cap 512 | 100 | 2.00 | 0.68 | 1.10 |
| v1, cap 512 | 300 | 15.09 | 0.30 | 1.01 |
| v2, cap 512 | 200 | 5.93 | 0.63 | 0.83 |
| v2, cap 512 | 400 | 18.87 | 0.84 | 1.06 |
| v3, cap 2048 | 150 | 3.2 | 0.40 | 1.00 |
| v3, cap 2048 | 350 | 11.3 | 0.32 | 0.93 |
| v3, cap 2048 | 600 | 22.5 | 0.23 | 0.99 |

F3 v4 names CSE at six of the seven floods and answers UNSURE at flood 100. Reproduce with `python scripts/f3_v4_fairness_check.py`.

**This table is a diagnosis, not a pass.** The outcomes were known. The step constants come from the 18 December fairness logs, a different run with the same request shape. The v3 values are copied from the project chat; the result files are still only on the DGX.

A second problem: the live view used the first method, the one that failed its [known-answer check](f3_b200_known_answer.md), not the interference method.

## The method, frozen

`twinloop/f3_incident.py` with `SERVER` from `scripts/f3_cases.py`. Input: the request log of one run (tenant, arrival, tokens, TTFT). It replays the log with every subset of the other tenants, 21 times with small changes in arrival times and up to 10% in server speed, splits the rise in the victim's TTFT p95 with Shapley shares, and answers OK, SELF, NON_LOAD, UNSURE or a tenant's name. It answers UNSURE when the largest part leads by less than 10% of the total, or when fewer than half of the replays agree. The speed range and the agreement share were chosen after looking at the rehearsal and the 54 fairness trials, so those two checks are not blind either. The simulator is `enginesim` at `5dba9c5`. The commit that merges this file fixes the method, `enginesim/` included. A later change to either needs a new plan.

## Cases and truth

28 cases in `scripts/f3_cases.py`, victim AIML, target 3 s, 3 repeats, shuffled:

| Family | Cases | What it tests |
|---|---:|---|
| flood | 4 | many ordinary requests |
| long-prompts | 4 | few long prompts, while a bystander sends the most requests |
| slots | 4 | long answers hold every slot, while the largest token count arrives too late to matter |
| mixed | 4 | victim and culprit both busy |
| self | 4 | the victim's own load |
| calm | 4 | nothing is wrong |
| pause | 4 | our own server is paused for 8 s |

The culprit is CSE in half of the cases and OPS in the other half. The truth comes from measurements only: the victim is measured with every subset of the other tenants, and the same decision rule is applied to those numbers. For a pause case the truth is NON_LOAD if the paused run breaches the target. If the measured parts are too close to call (within 10% of the total), the case is not scored and is listed.

## Verdict

**PASS** needs all three:

1. F3's answer equals the truth in at least 95% of scored cases. UNSURE counts as wrong.
2. F3 is right more often than blaming the most requests and than blaming the most tokens.
3. Where a tenant is the cause, the modeled rise is 0.5 to 2.0 times the measured rise in at least 90% of cases.

**INCONCLUSIVE** if fewer than 20 cases can be scored. **INVALID** if the manifest is not `completed`, any request failed, a case is incomplete, or the server log does not show `max_num_seqs` 512. **FAIL** otherwise. The run stops at the first trial with a failed request. The launcher does not write `completed` if GPU memory moved by more than 400 MiB during the cases, or differs by more than that before and after the run, because someone else may then have used the GPU. (Added on 23 December, before any case was measured.)

**Changed on 25 December 2026, after J6 had run three times and before anyone read a result.** The launcher rejected all three runs, although nobody else was there. Our own server with 512 slots takes 616 MiB more once, about 10 seconds after its first load, and the limit was 400 MiB. So one step up of at most 800 MiB during the cases now counts as ours; before and after it the memory must stand still within 400 MiB, and the idle memory before and after the run is judged as before. A visitor who takes 400 to 800 MiB during the run and leaves before its end would still be seen, one who stays shows up in the idle memory. **J6 is measured once more over the holiday weekend, and that run counts.** The three rejected runs get no verdict. Only if the new run is not complete by 30 December, the first of the three counts instead, if `scripts/recheck_j6.py` accepts it. This is fixed now, whatever any of them says. Cases, marks and the F3 rule are unchanged.

## Prediction

In a rehearsal on 20 simulated servers whose step constants each differed from F3's by up to 15%, F3 was right in 97.3% of 555 cases (most requests 66.1%, most tokens 69.7%) and 15 of 20 servers passed. With differences up to 30%: 97.6% of 552 cases, and 19 of 20. MODELED: the rehearsal shares its scheduler with F3, so the real result is likely worse. Every miss is in the `mixed` family, mostly answered UNSURE. An innocent tenant was named in 3 of the 1,107 cases.

## Run and score

About 75 to 90 minutes, estimated from the simulated drain times. On a clean checkout of the merged commit, with the ops venv active and the GPU idle:

```
ulimit -n 65536
CASES=1 bash scripts/dgx_f3_coalitions.sh
python scripts/f3_cases.py score <output>/coalitions/f3_cases.jsonl --json-out <output>/f3_v4_verdict.json
```

## Limits

- One GPU, one model, one configuration, three tenants, bursts of two seconds.
- 28 cases cannot prove 95% accuracy in general. Even 28 right out of 28 only bounds the true rate above about 90% (one-sided 95% confidence).
- The cases were chosen by us, and most have a clear cause.
- The pause stops the whole API process. A partly slow GPU is not tested.
