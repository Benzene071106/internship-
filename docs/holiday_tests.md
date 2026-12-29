# Tests over the holiday weekend, 25 to 28 December 2026

`~/holiday_slot.sh` waits on the DGX behind all earlier jobs. It starts [`scripts/holiday.sh`](../scripts/holiday.sh) once the tag `holiday-approved` is on the newest commit of main. That script runs the tests of [`configs/holiday_tests.txt`](../configs/holiday_tests.txt) one after the other.

- **Approval.** Before every start it checks that the tag is on the newest main, and it runs exactly that version. If main moves without the tag, it waits.
- **Quiet GPU.** A test starts after 5 quiet minutes, on an empty GPU or beside the known 15,324 MiB of another tenant ([rule](evidence/shared_gpu_amendment.md)).
- **Visitors go first.** If the memory moves by more than 400 MiB, the test stops within seconds, and our vLLM with it. It goes on in the next quiet window. A visitor costs no start.
- **No choosing by result.** A test that was measured to the end has a `result.json` and is never run again. Nothing is scored here. A test that breaks by itself gets three starts per version.
- **Rounds.** Exit code 3 means that one round is measured and the test wants to be called again, at most 20 times per version. The sweeps J9, J11 and J10 work like this. J9 is on the list in case its own queue did not measure it; if it did, nothing is measured again. `END_BY` tells them when to be finished: one hour before the worst case, or 29 December 14:00 after it.
- **To stop everything:** `touch ~/holiday.stop`.

**Repeats.** J6, alignment, the prefix sweep and J4 are on the list too, because the first three starts of 25 December failed for reasons of our own ([J6](evidence/f3_v4_prereg.md), [alignment](evidence/align_probe_prereg.md)). Tiwari agreed to that on 25 December. If one of them has a valid result by then, it is not measured again.

On 25 December the college had no internet from 19:52 to 13:38 IST. The fault scorecard, the security check and the package check ended without a result, because they asked for something online. They are on the list again (`scripts/after_outage.sh`). vLLM no longer asks Hugging Face for anything, and an approved version goes on when GitHub does not answer.

**Second round.** Tests of repaired versions run from a fixed commit of their own branch (`scripts/at_commit.sh`), so nothing that a waiting test uses changes on main. The first is F4's (`f4-round2`), with 39 new episodes. Its plan, `docs/evidence/f4_round2_prereg.md`, is on that commit, pushed before the run. F1's (`f1-round2`, the calibrated second model, `docs/evidence/second_model_prereg.md`), F3's (`f3-round2`, long incidents for v6, `docs/evidence/f3_third_prereg.md`) and F2's (`f2-v5`, a version that decides more often, `docs/evidence/f2_v5_prereg.md`) follow in the same way. First-round verdicts stay.

**Added on Monday 28 December**, each from its own fixed commit with its plan and marks written before the run. The list now ends on Wednesday 30 December, 08:00 IST.

- `worst-case-2`: the disasters of the first worst case with new traffic, on Monday night. F3 v7 and F4 v6 count (`docs/evidence/worst_second_prereg.md`). It takes the place of `worst-case` on the list, whose only night is over.
- `whole-chain`: from a flood to the approved remedy and back, ten episodes. The approver in it is a scripted test identity, not a person.
- `scorecard-2`: the fault scorecard with the faults in another order (`docs/scorecard_gpu.md`).
- `whole-chain-live`: eight new floods on a Gateway that takes a new limit without a restart (`docs/evidence/whole_chain_live_prereg.md` on its commit). Scripted approver again.
- `ha-gpu`: two Gateways and PostgreSQL in front of one vLLM, with replaced and killed parts (`docs/ha_gpu.md` on its commit). One machine, so no proof of several servers.
- `gateway-soak`: one Gateway in front of vLLM for up to 8 hours (`docs/evidence/long_soak_prereg.md`). Last, so nothing waits behind it.

Results are in `~/sweeps/holiday-<name>/`, those of J6 and the probes in their usual folders. A test gets `--out <folder>`, from its second start on also `--resume`, and `--base --model --pid --vllm-log` if the runner starts vLLM for it.

## Scoring

`bash scripts/score_finished.sh 2>&1 | tee -a ~/score_finished.log` scores J9, J10, J11, J6, J3, the second F3 test and the worst case, each as soon as it is finished and only once. It ends with a list of all verdicts. Then `bash scripts/export_results.sh` packs everything.

**Both F3 tests again.** `f3-second` (26 and 27 December) and `f3-round2` (27 December) ended as INVALID after 2 to 3 minutes: the runner allowed 1,024 open files, and requests failed with "Too many open files". That was our own setting. Nothing was scored and no answer of F3 was looked at. The runner now allows 65,536. Both tests start again from zero in new folders, `f3-second-b` and `f3-round2-b`, with the same code, cases and marks. The old folders stay as they are.

**Two tests of F4 again, for the same reason.** `f4-round2` lost 20,866 of 92,680 requests (INVALID), and `f4-late-probe` lost some in its largest burst, so it was not scored. Both start again from zero as `f4-round2-b` and `f4-late-probe-b`, with the same commit, episodes and marks. No verdict of either was seen.

**F1's second model again.** `f1-round2` has the verdict FAIL, and that stays. Nine of its 18 cells had failed requests, seven because the load client reused connections that vLLM had closed, and two because it took an answer without visible text for a failure. `f1-round3` has a repaired client and 18 new cells with the same frozen constants and marks (`docs/evidence/second_model_repeat_prereg.md` on its commit).

**The F3 tests paused before every first trial (28 December).** Their own check took the 612 MiB that our vLLM adds at its first load for another user. It now allows that one step, as this runner does (`docs/evidence/f3_second_prereg.md`). No trial had been saved. `f3-round2-b` runs from 394cb1d, which is 71d1c0f plus this change.

**F1's quick calibration again (Tiwari, 28 December).** In `f1-round3` the frozen calibration passed and the quick one failed (27.4% and 32.8%; that FAIL stays). `f1-quick` runs a repaired quick calibration on 12 new cells, seed 97, with the same marks (15% with fixed clients, 20% with random arrivals, both needed). It scores itself: `~/sweeps/holiday-f1-quick/result.json`, key "quick". Plan: `docs/evidence/quick_calibration_prereg.md` on its commit.

**F3's third test again (29 December).** `f3-round2-b` ended INVALID at trial 22 of 72, the first trial with a frozen server: requests that the test's Gateway sent on idle connections while vLLM was frozen were lost. `f3-round2-c` runs from fc1cdcf (394cb1d plus a new connection for every request in this test), from zero in a new folder, with the same cases, marks and predictions (`docs/evidence/f3_third_prereg.md` on that commit). The INVALID stays in the report.
