# DGX days, 23 to 31 December 2026

What to run, in which order, and what to do if the GPU is taken. The DGX is reachable only from the college network.

**Rules that do not bend:** never `FORCE=1`, never a looser gate, never a dummy GPU process. Stop only programs that we started, by PID. Leave `~/f3-run`, `~/phase2-run`, `~/j5-run` and `~/j7-run` alone. Score every test once.

**Changed on 23 December:** someone has held 15,324 MiB at 0% use since 21 December, and Tiwari decided to run beside it. J7 starts with `scripts/start_j7_shared.sh` ([why, and what it weakens](evidence/shared_gpu_amendment.md)). While that memory is there, run `export SHARED_BASELINE_MIB=15324` in the terminal before you start any later test, `night.sh` included. If the GPU is free again, `unset SHARED_BASELINE_MIB`: the 954 MiB gate then applies.

**Changed again on 23 December, 15:07 IST:** J7 and J8 are judged cell by cell ([rule](evidence/cell_rule_amendment.md)). `scripts/fill_cells.sh` measures the disturbed cells again. Then build one folder per test and score that folder instead of the run, once: `python3 -m b200.clean_cells --out ~/sweeps/cells-j7 ~/sweeps/*j7-*` and the same with `j8`.

**After J9:** `scripts/after_j9.sh` runs everything that is left, in this order: alignment, J6, J3, prefix sweep, fault scorecard, J4. It takes about 9 GPU hours, waits up to 5 days for quiet stretches, and repeats a disturbed test up to three times. It replaces `night.sh` below. J9 itself is scored on `~/sweeps/cells-j9`.

**Until J7 starts, nothing that touches `b200`, `scripts`, `twin`, `twinloop`, `configs` or `docs/evidence` is merged:** its launcher would refuse.

## 1. Look first (5 min)

```bash
source ~/venvs/ops/bin/activate
git clone -q -b twin/all-night https://github.com/Benzene071106/internship- ~/day-run && cd ~/day-run
bash monitoring/dgx/status.sh
```

The branch `twin/all-night` is PR 200. It has this page and everything below before the merge. After the merge, leave out `-b twin/all-night`.

**Will our scoring accept a run? (one minute)** In December nvidia-smi inside our container did not list other people's processes. So the scorers look at GPU memory instead: it must stand still during a sweep, and be the same as in another sweep of the same server. See how the older sweeps look:

```bash
python3 scripts/gpu_alone.py --look ~/sweeps
```

Send Claude the output **before J7 is scored**. Good: memory moves by at most 400 MiB within `onerun-*` and `j5-*`, and is within 400 MiB of each other between them. If not, the check would refuse even a clean J7, and its limit must be looked at first. "Process IDs in 0 of N samples" is fine.

## 2. Rehearse without the GPU (5 min)

This uses a stand-in for vLLM. It shows that Python packages, Prometheus and Alertmanager are in place. The result says `NOT SCORED`, and that is right.

```bash
python3 -m stress.scorecard_gpu --rehearse --scale 0.03 --out /tmp/rehearsal-$$ 2>&1 | tail -30
```

## 3. Decide

| The GPU shows | Do |
|---|---|
| 15,324 MiB, 400 more or less, under 5% | Start J7 with `scripts/start_j7_shared.sh`. Go to A. |
| 954 MiB or less | Ask Claude: J7 can then run on a GPU of our own, with its original gate. |
| Anything else, and someone owns it | Ask the owner or the lab to free it. Go to B while you wait. |

**J7 comes first, whatever else is ready:** most later tests wait for it, and until it starts nothing may be merged that they need.

### A. The GPU is free

All tests together need **about 16 GPU hours**: one day and one night, plus 1.5 hours for J4. Times are estimates.

| Order | Test | Time | Starts only after | Needs PR 200 on main | If the GPU is taken |
|---:|---|---:|---|---|---|
| 1 | **J7**: F2 on new shapes, also scores the simulator | 2 h 30 min | nothing | no; **no merge before it starts** | waits up to 24 h |
| 2 | **Alignment**: are steps slow when tokens are not a multiple of 4? | 5 to 25 min | J7 | yes | stops at once; run it again later |
| 3 | **Fault scorecard** on real vLLM | 1 h 55 min | nothing, but no queue of ours may be waiting | no | stops at once; or use B |
| 4 | **J8**: random arrivals, for F1 and F2 | 2 h 40 min | J7, tag `j8-approved` | yes | waits up to 24 h |
| 5 | **J6**: F3 v4, 28 known-answer cases | 1 h 30 min | nothing | yes | stops at once; run it again later |
| 6 | **J3**: F4 v3, early warnings on real latencies | 2 h 40 min | J7 has started | yes | stops at once; run it again later |
| 7 | **J9**: F2 on new shapes with random arrivals | 1 h 10 min | J8, tag `j9-approved` | yes | waits up to 24 h |
| 8 | **Prefix sweep**: prompts that share a beginning | 1 h 5 min | J7, alignment, J8 | yes | stops at once; run it again later |
| 9 | **J4**: another model | 1 h 20 min | J7, alignment, J8, a model on the DGX | yes | stops at once; run it again later |

**If it does not fit before 31 December, drop from the bottom:** first J4, then the prefix sweep, then J9. Keep 1 to 6: they are the only tests of what F1 to F4 and the alerts already claim. The last three widen those claims, and without them we only say less.

Plans: [alignment](evidence/align_probe_prereg.md), [fault scorecard](scorecard_gpu.md), [prefix sweep](evidence/prefix_sweep_prereg.md), [J4](evidence/model_sweep_prereg.md). The others: [J3](f4_j3_plan.md), [J6](evidence/f3_v4_prereg.md), [J8](evidence/open_loop_prereg.md), [J9](evidence/f2_new_shapes_prereg.md).

#### J8 right after J7 (decided on 23 December)

Tiwari wants J8 to start as soon as J7 ends, whether J7 finished or stopped. J8's plan does not need J7. The alignment probe moves behind J8. Start this once while J7 runs, after the merge and the tags below. It starts J8 and nothing else:

```bash
source ~/venvs/ops/bin/activate
git clone -q https://github.com/Benzene071106/internship- ~/gpu-run && cd ~/gpu-run &&
SHARED_BASELINE_MIB=15324 nohup setsid bash scripts/j8_after_j7.sh > ~/j8_queue.log 2>&1 < /dev/null &
```

#### While J7 runs: merge, then tag, then leave main alone

1. Merge **only [PR 200](https://github.com/Benzene071106/internship-/pull/200)**. Mark it ready for review first, then choose "Create a merge commit", not squash. It contains 186, 190, 192, 193, 194, 196, 198 and 199, and GitHub then marks those as merged by itself. Do not merge them separately.
2. Set both tags on that merge commit. J8 and J9 start only while their tag is on the newest commit of main.

```bash
git fetch origin main && git tag j8-approved origin/main && git tag j9-approved origin/main && git push origin j8-approved j9-approved
```

3. **Merge nothing more until J9 has started.** One more merge, and J8 or J9 waits forever. If it happens, move the tags.

If you prefer, ask Claude in the project chat to merge and tag.

#### When J7 is COMPLETE: one clone for everything else

```bash
source ~/venvs/ops/bin/activate && ulimit -n 65536
git clone -q https://github.com/Benzene071106/internship- ~/gpu-run && cd ~/gpu-run
bash scripts/run_probe.sh align
```

First check that nobody else used the GPU during J7. The v3 scorer is frozen and does not look. Unless this prints OK, score nothing and ask. INVALID means that someone was there, NOT CONFIRMED that nobody can tell:

```bash
cd ~/gpu-run && finished() { dirname "$(grep -ls '"status": "COMPLETE"' ~/sweeps/"$1"-*/f1_grid_manifest.json | head -1)"; }
j7=$(finished j7) && echo "$j7"
python3 scripts/gpu_alone.py "$j7"
```

Then score J7 in the same terminal, once each:

```bash
cd ~/score-run && git fetch -q origin --tags && git checkout -q j7-approved
python3 scripts/f2_v3_score.py "$j7" --json-out ~/f2_v3_score.json
cd ~/gpu-run
python3 scripts/f2_v4_score.py "$j7" --json-out ~/f2_v4_score.json
python3 scripts/engine_sim_score.py "$j7" --json-out "$j7/engine_sim_score.json"
python3 scripts/f1_sim_band_score.py "$j7" --json-out ~/f1_band_j7.json
```

Then the fault scorecard. **Do not queue J8 before it is done:** the scorecard kills its own vLLM on purpose for 5 minutes, and a waiting queue would take the free GPU.

```bash
cd ~/gpu-run && nohup setsid python3 -m stress.scorecard_gpu --out ~/sweeps/scorecard-gpu-$(git rev-parse --short=7 HEAD) > ~/scorecard_gpu.log 2>&1 < /dev/null &
tail -f ~/scorecard_gpu.log
```

To stop it early, `kill <PID>` of the `stress.scorecard_gpu` process. It then stops its own vLLM too. A stopped run has no score.

#### Before you leave: the night, about 9 hours

`scripts/night.sh` runs J8, J6, J3, J9 and the prefix sweep, one after the other. If one fails, the next still runs. If someone takes the GPU, it waits up to 3 hours before each job, then skips that job. The end of the log lists how each job ended. **If the first lines warn about a missing tag, stop it, set the tags and start again:** without them J8 and J9 are skipped. A second start repeats no finished job. It renames the folder of a stopped J8, J3, J9 or prefix sweep to `stopped-...` and runs that job from the beginning.

```bash
cd ~/gpu-run && source ~/venvs/ops/bin/activate
nohup setsid bash scripts/night.sh > ~/night.log 2>&1 < /dev/null &
sleep 5; cat ~/night.log
```

To stop it, take the PID from the first line of the log: `kill -TERM -- -PID`. That also stops our vLLM.

It was rehearsed with shortened runs, a fake vLLM and a fake GPU: a full night, a night in which another user took the GPU, and one in which vLLM died in the middle of two jobs. The real GPU has not seen it.

#### The next day

Score, once each. The scorers leave the ten sealed J8 cells closed; do not open them by hand. If another process used the GPU during a sweep, or that cannot be ruled out, they say so and score nothing. That run has no verdict. Keep its folder and ask.

```bash
cd ~/gpu-run
finished() { dirname "$(grep -ls '"status": "COMPLETE"' ~/sweeps/"$1"-*/f1_grid_manifest.json | head -1)"; }
j8=$(finished j8) j9=$(finished j9) j3=$(finished j3) j6=$(ls -dt ~/sweeps/dgx-f3-coalitions-*/ | head -1)
python3 scripts/open_loop_score.py $j8 --json-out ~/open_loop_score.json
python3 scripts/engine_sim_score.py $j8 --json-out $j8/engine_sim_score.json
python3 scripts/f1_sim_band_score.py $j8 --json-out ~/f1_band_j8.json
python3 scripts/f2_rate_score.py $j8 --json-out ~/f2_rate_score.json
python3 scripts/f2_rate_score.py $j9 --json-out ~/f2_new_shapes_score.json
python3 scripts/f3_cases.py score $j6/coalitions/f3_cases.jsonl --json-out ~/f3_v4_verdict.json
python3 -m forecast.j3 score $j3 --json-out ~/f4_j3_score.json
```

**An exit code of 0 is not a pass.** It says only that the job reached its end. The prefix sweep scores itself. Then J4, if a model with another architecture is on the DGX:

```bash
grep -A1 '"architectures"' ~/hf/hub/models--*/snapshots/*/config.json
cd ~/gpu-run && MODEL=Qwen/Qwen3-30B-A3B-FP8 nohup setsid bash scripts/run_probe.sh model > ~/model_run.log 2>&1 < /dev/null &
```

#### Where the launchers' rules collide

| Collision | How this order avoids it |
|---|---|
| J8 and J9 need their tag on the newest main, and PR 200 still goes into main | Merge PR 200 first, then tag, then no merge until J9 has started |
| The alignment, prefix and J4 launcher refuses while a J7, J8 or J9 queue is waiting | Never start a queue ahead of them; `scripts/night.sh` runs one job at a time |
| The scorecard frees the GPU when it kills vLLM, and a waiting J8 or J9 would start | J8 is queued only after the scorecard |
| J6 and the scorecard accept up to 2,048 MiB in use, the others 954 | They can start when J7 cannot. Do not start them while J7 waits |
| Everything after J7 needs its manifest to say `COMPLETE` | If J7 ends as `INCOMPLETE`, only the scorecard, J6 and J3 can run. Ask before starting J7 again |

### B. Someone holds the GPU

The fault scorecard can still run, in the [functional mode](gpu_session.md#functional-mode) for a shared GPU. It needs 90,000 MiB free, takes 45% of the memory, and proves nothing about speed. **Agree on it with whoever holds the GPU first.** It must start before about 15:20, because functional runs end by 17:30. J7 cannot start while it runs.

```bash
cd ~/day-run && sha=$(git rev-parse --short=7 HEAD)
nohup setsid python3 -m stress.scorecard_gpu --functional --out ~/sweeps/functional-scorecard-$sha > ~/scorecard_gpu.log 2>&1 < /dev/null &
tail -f ~/scorecard_gpu.log
```

**Two security checks on real vLLM (about 10 minutes)** run under the same conditions: 90,000 MiB free, and whoever holds the GPU agrees. They test that tenants do not share the prefix cache, and that a client who hangs up is still charged. The script refuses if the GPU is free and J7 is waiting, because J7 goes first. If the GPU is freed meanwhile, J7 starts after it.

```bash
cd ~/day-run && git pull -q
python3 -m stress.security_gpu --out ~/sweeps/functional-security-$(date +%H%M)
```

It has run only against a stand-in for vLLM so far.

If the GPU is freed in the evening, J7 starts by itself.

## 4. Without the GPU, at any time

**New GPU exporter.** The running one does not report XID errors. Find the PID of ours, stop that one only, and start the new one:

```bash
pgrep -af nvml_exporter
kill <PID>
cd ~/day-run && nohup setsid python3 -m exporter.nvml_exporter > ~/nvml_exporter.log 2>&1 < /dev/null &
sleep 3; curl -s 127.0.0.1:9400/metrics | grep -E "nvml_gpu_readable|xid"
```

Then the two new GPU rules can go into Grafana.

**Bring the F3, J1, J2 and J5 results home.** They exist only on the DGX. This packs small result files, with checksums, without raw requests and without the sealed J8 cells:

```bash
cd ~/sweeps && find onerun-* phase2-* j5-* j7-* j8-* j9-* j3-* align-* prefix-* model-* dgx-f3-coalitions-* scorecard-gpu-* -type f -size -2M \( -name '*.json' -o -name '*.md' -o -name 'point.csv' \) \
  ! -path '*/server/*' ! -path '*/p1024_o256-rate*' ! -path '*/p512_o128-rate*' -print0 2>/dev/null | sort -z | tar --null -T - -czf ~/results-20261223.tar.gz
sha256sum ~/results-20261223.tar.gz && du -h ~/results-20261223.tar.gz
```

Download it with the browser, or push it to a branch from the DGX. If you push, type the login yourself.

**Do the metric names match?** While any vLLM of ours is serving, this must print five lines. The alerts depend on them:

```bash
curl -s 127.0.0.1:8000/metrics | grep -E "^vllm:(num_requests_running|num_requests_waiting|generation_tokens_total|kv_cache_usage_perc|prompt_tokens_total)[{ ]"
```

## 5. Before you leave

- `bash monitoring/dgx/status.sh` once more, and keep the output.
- J7, a queue or the night script may run on without you. Nothing else of ours should be left running.
- Log out of the terminal.
